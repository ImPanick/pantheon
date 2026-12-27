# SPDX-License-Identifier: AGPL-3.0-or-later
"""A board plans: epics with stories, sprints on an Agile board, phases on a
Waterfall one (`B2710`, `src/boards/planning.py`).

The owner, 2026-12-24, passing on a buddy's list (Agile, Waterfall, Stories,
Calendar, Epic, Sprint): "make something meaningful in Pantheon for it". These
pin what each word does on the server, where a prompt can't talk it round, and
that a board made before this is worked exactly as it was.
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta

import pytest

from src.boards import goals as G
from src.boards import planning as P
from src.boards import pulse
from src.boards import service as S
from src.boards import tool as BT
from src.boards.errors import BoardRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, MEMBER, as_person, signed_in

ADA = S.Actor(ADMIN)
APOLLO = S.Actor(ADMIN, agent="apollo")
CHAT = S.Actor(ADMIN, agent="chat")


@pytest.fixture
def db(apollo_db, monkeypatch):  # noqa: F811
    import routes.board_routes as board_routes
    monkeypatch.setattr(board_routes, "SessionLocal", apollo_db)
    s = apollo_db()
    yield s
    s.close()


def _board(db, method=None, **kw):
    b = S.create_board(db, ADA, name=kw.pop("name", "Pantheon"), method=method, **kw)
    db.commit()
    return b


def _card(db, b, title, **kw):
    c = S.add_card(db, kw.pop("by", ADA), b.id, title=title, **kw)
    db.commit()
    return c


def _at(db, card):
    db.refresh(card)
    return S._column_kind(db, card)


def _refused(status, words, fn, *a, **kw):
    with pytest.raises(BoardRefused) as e:
        fn(*a, **kw)
    assert e.value.status == status and words in str(e.value.sentence), e.value.sentence


def _done(db, *cards):
    for c in cards:
        S.move_card(db, ADA, c.id, "done")
    db.commit()


# ── a board made before this ────────────────────────────────────────────────

def test_a_board_that_picks_nothing_is_on_flow_and_has_no_stages(db):
    b = _board(db)
    v = S.view(db, ADA, b.id)
    assert b.method is None and v["method"] == "flow"
    assert v["stages"] == [] and v["waits"] == [] and v["pace"] is None
    c = _card(db, b, "Fix the login")
    for col in ("ready", "in_progress", "review", "done"):
        S.move_card(db, ADA, c.id, col)
        db.commit()
    assert _at(db, c) == "done"
    _refused(409, "on Flow", P.add_stage, db, ADA, b.id, name="Sprint 1")


def test_the_new_columns_arrive_on_an_old_database(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from core.database import _migrate_add_board_planning_columns
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE boards (id VARCHAR PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE board_cards (id VARCHAR PRIMARY KEY)"))
        conn.execute(text("INSERT INTO boards VALUES ('b1')"))
    _migrate_add_board_planning_columns(engine)
    _migrate_add_board_planning_columns(engine)
    have = {t: {c["name"] for c in inspect(engine).get_columns(t)} for t in ("boards", "board_cards")}
    assert {"method", "sprint_days"} <= have["boards"] and {"stage_id", "points", "starts"} <= have["board_cards"]
    with engine.connect() as conn:
        assert conn.execute(text("SELECT method FROM boards")).scalar() is None
    engine.dispose()


# ── epics and stories ───────────────────────────────────────────────────────

def test_an_epic_is_its_stories_progress_and_is_in_no_column(db):
    b = _board(db)
    S.update_column(db, ADA, b.id, "backlog", {"wip_limit": 2})
    epic = _card(db, b, "People can sign in", kind="epic")
    one = _card(db, b, "Sign in with a password", kind="story", parent=epic.id, points=3)
    two = _card(db, b, "Reset a password", kind="story", parent=epic.id, points=5)
    v = S.view(db, ADA, b.id)
    back = next(c for c in v["columns"] if c["kind"] == "backlog")
    assert back["count"] == 2, "the epic fills no room in its column"
    got = next(c for c in v["cards"] if c["id"] == epic.id)["epic"]
    assert (got["state"], got["total"], got["points"]) == ("todo", 2, 8)
    _done(db, one)
    got = S.card_view(db, ADA, epic.id)["epic"]
    assert (got["state"], got["done"], got["points_done"], got["unit"]) == ("doing", 1, 3, "points")
    _refused(409, "still open", S.move_card, db, ADA, epic.id, "done")
    _done(db, two)
    assert S.card_view(db, ADA, epic.id)["epic"]["state"] == "finished"
    _done(db, epic)
    assert S.card_view(db, ADA, epic.id)["epic"]["state"] == "done"
    assert S.card_view(db, ADA, one.id)["parent"]["ref"] == f"PAN-{epic.number}"


def test_an_epic_holds_no_epic_and_a_card_at_work_does_not_become_one(db):
    b = _board(db, "agile")
    epic = _card(db, b, "Epic one", kind="epic")
    _refused(409, "inside another card", S.add_card, db, ADA, b.id, title="Epic two", kind="epic", parent=epic.id)
    story = _card(db, b, "A story", kind="story", parent=epic.id)
    _refused(409, "inside another", S.update_card, db, ADA, story.id, {"kind": "epic"})
    planned = _card(db, b, "In a sprint", stage="Sprint 1")
    _refused(409, "isn't in one", S.update_card, db, ADA, planned.id, {"kind": "epic"})
    _refused(409, "its stories are", S.update_card, db, ADA, epic.id, {"stage_id": "Sprint 1"})


def test_autopilot_never_sorts_starts_or_tests_an_epic(db, monkeypatch):
    b = _board(db, autopilot="auto")
    epic = _card(db, b, "Too big for a card", kind="epic", column="inbox")
    S.move_card(db, ADA, epic.id, "ready")
    db.commit()
    assert pulse.untriaged(db, b) == [] and pulse.startable(db, b) == []
    _refused(409, "no lead of its own", G.propose, db, APOLLO, epic.id)
    _refused(409, "claim one of those", S.claim, db, CHAT, epic.id)


# ── a plan, and the yes to it ───────────────────────────────────────────────

STORIES = [
    {"title": "Sign in with a password", "as_a": "member", "want": "to sign in", "so_that": "my chats are mine",
     "acceptance": ["A wrong password is refused"], "points": 3},
    {"title": "Reset a password", "points": 5, "after": [1]},
    {"title": "Sign out everywhere", "points": 2, "after": ["Reset a password"]},
]


def test_an_agents_plan_is_a_draft_until_a_person_uses_it(db):
    b = _board(db)
    got = P.plan_epic(db, CHAT, b.id, title="People can sign in", stories=STORIES, why="Asked for in chat")
    db.commit()
    epic, stories = got["epic"], got["stories"]
    assert got["draft"] and [_at(db, c) for c in stories] == ["inbox"] * 3
    assert stories[0].body == "As member, I want to sign in, so that my chats are mine."
    assert [c.number for c in S.blockers(db, stories[1])] == [stories[0].number]
    assert [c.number for c in S.blockers(db, stories[2])] == [stories[1].number], "a title names a story too"
    assert S.card_view(db, ADA, epic.id)["epic"]["state"] == "draft"
    from routes.board_routes import needs_you
    assert needs_you(db, b) == 1, "one thing to say yes to, not one a story"
    assert pulse.untriaged(db, b) == [], "Apollo doesn't sort a plan nobody has said yes to"
    _refused(403, "person's call", P.use_plan, db, APOLLO, epic.id)
    assert P.use_plan(db, ADA, epic.id)["stories"] == 3
    db.commit()
    assert [_at(db, c) for c in stories] == ["backlog"] * 3 and _at(db, epic) == "backlog"
    assert needs_you(db, b) == 0
    _refused(409, "no plan waiting", P.use_plan, db, ADA, epic.id)


def test_planning_again_replaces_a_draft_and_dropping_one_keeps_the_epic(db):
    b = _board(db)
    first = P.plan_epic(db, CHAT, b.id, title="People can sign in", stories=STORIES)
    db.commit()
    again = P.plan_epic(db, APOLLO, card=f"PAN-{first['epic'].number}", stories=["Only this"])
    db.commit()
    assert [c.title for c in P.stories_of(db, first["epic"])] == ["Only this"]
    assert again["draft"]
    P.drop_plan(db, ADA, first["epic"].id)
    db.commit()
    assert P.stories_of(db, first["epic"]) == [] and not first["epic"].archived
    assert S.card_view(db, ADA, first["epic"].id)["epic"]["state"] == "empty"


def test_a_plan_leaves_out_what_is_already_on_the_board_and_refuses_a_circle(db):
    b = _board(db)
    have = _card(db, b, "Reset a password")
    got = P.plan_epic(db, CHAT, b.id, title="People can sign in", stories=STORIES)
    db.commit()
    assert [x["ref"] for x in got["left_out"]] == [f"PAN-{have.number}"] and len(got["stories"]) == 2
    assert have.parent_id is None and _at(db, have) == "backlog", "a person's card isn't taken into a draft"
    _refused(400, "each wait on the other", P.plan_epic, db, CHAT, b.id, title="Loop",
             stories=[{"title": "A", "after": [2]}, {"title": "B", "after": [1]}])
    db.rollback()
    _refused(400, "isn't another story", P.plan_epic, db, CHAT, b.id, title="Gap",
             stories=[{"title": "A", "after": [7]}])


def test_an_agent_files_a_plan_whole_past_its_cards_an_hour_but_only_so_many(db):
    b = _board(db)
    P.plan_epic(db, CHAT, b.id, title="Big", stories=[f"Piece {i}" for i in range(S.AGENT_CARDS_PER_HOUR + 5)])
    db.commit()
    for i in range(P.PLANS_PER_HOUR - 1):
        P.plan_epic(db, CHAT, card="PAN-1", stories=[f"Round {i}"])
    db.commit()
    _refused(429, "plans on this board", P.plan_epic, db, CHAT, card="PAN-1", stories=["One more"])


def test_a_goal_plans_only_the_epic_it_was_handed(db):
    b = _board(db)
    epic = _card(db, b, "Mine", kind="epic")
    _card(db, b, "Not mine", kind="epic")
    got = G.delegate(db, ADA, epic.id, start=False, pick=lambda *a: None)
    db.commit()
    brief = got["goal"].brief
    assert "Plan it; don't build it" in brief and "plan_epic" in brief and "QA hand-off" not in brief
    lead = S.Actor(ADMIN, agent=G.goal_agent(got["goal"].id))
    _refused(403, "you were handed", P.plan_epic, db, lead, card="PAN-2", stories=["Sneak"])
    _refused(403, "you were handed", P.plan_epic, db, lead, b.id, title="Another", stories=["Sneak"])
    assert P.plan_epic(db, lead, card=epic.id, stories=["First step"])["draft"]
    got["goal"].state = "done"
    db.commit()
    from routes.board_routes import needs_you
    assert needs_you(db, b) == 1, "a plan its goal wrote still waits for the yes"
    _refused(409, "waiting for your yes", G.delegate, db, ADA, epic.id)


# ── Agile ───────────────────────────────────────────────────────────────────

def test_an_agile_board_runs_one_sprint_and_carries_what_is_left(db):
    b = _board(db, "agile", sprint_days=7)
    assert [s.name for s in P.stages_of(db, b)] == ["Sprint 1"]
    _refused(409, "is empty", P.start_stage, db, ADA, b.id)
    one = _card(db, b, "One", stage="Sprint 1", points=3)
    two = _card(db, b, "Two", stage="next", points=5)
    later = _card(db, b, "Later")
    got = P.start_stage(db, ADA, b.id)
    db.commit()
    assert got["ready"] == 2 and _at(db, one) == _at(db, two) == "ready" and _at(db, later) == "backlog"
    s = S.view(db, ADA, b.id)["stages"][0]
    assert s["state"] == "active" and s["days_left"] == 6 and s["burn"] == [{"day": s["from"], "left": 8}]
    P.add_stage(db, ADA, b.id)
    _refused(409, "still running", P.start_stage, db, ADA, b.id, "Sprint 2")
    _done(db, one)
    fin = P.finish_stage(db, ADA, b.id)
    db.commit()
    assert fin["carried"] == 1 and fin["next"].name == "Sprint 2" and two.stage_id == fin["next"].id
    assert one.stage_id == fin["stage"].id, "what it finished stays its record"
    v = S.view(db, ADA, b.id)
    assert v["pace"] == {"sprints": 1, "points": 3, "cards": 1}
    _card(db, b, "Three", stage="Sprint 2", points=8)
    assert S.view(db, ADA, b.id)["stages"][1]["over_pace"] is True


def test_a_card_joining_the_running_sprint_is_ready_and_a_finished_one_takes_none(db):
    b = _board(db, "agile")
    _card(db, b, "One", stage="1")
    P.start_stage(db, ADA, b.id)
    c = _card(db, b, "Late idea")
    S.update_card(db, ADA, c.id, {"stage_id": "current"})
    db.commit()
    assert _at(db, c) == "ready"
    P.finish_stage(db, ADA, b.id, carry="backlog")
    db.commit()
    assert c.stage_id is None
    _refused(409, "is finished", S.update_card, db, ADA, c.id, {"stage_id": "Sprint 1"})
    _refused(409, "stays in the board's record", P.remove_stage, db, ADA, b.id, "Sprint 1")


def test_autopilot_starts_only_the_running_sprints_cards(db):
    b = _board(db, "agile", autopilot="auto")
    c = _card(db, b, "In it", stage="Sprint 1")
    out = _card(db, b, "Not in it", column="ready")
    assert pulse.startable(db, b) == [] and "No sprint is running" in P.out_of_turn(db, b, c)
    P.start_stage(db, ADA, b.id)
    db.commit()
    assert [x.id for x in pulse.startable(db, b)] == [c.id]
    _refused(409, "isn't in Sprint 1", G.delegate, db, APOLLO, out.id)
    filed = _card(db, b, "Found on the way", by=CHAT)
    pulse.triage(db, b, filed, pick=lambda *a: None)
    db.commit()
    assert _at(db, filed) == "backlog", "new work waits to be planned, not in Ready"


def test_apollo_plans_the_next_sprint_and_leaves_the_running_one_alone(db):
    b = _board(db, "agile")
    c = _card(db, b, "One", stage="Sprint 1")
    idea = _card(db, b, "Idea", by=CHAT)
    P.start_stage(db, ADA, b.id)
    two = P.add_stage(db, APOLLO, b.id, goal="Sign-in works")
    S.update_card(db, APOLLO, idea.id, {"stage_id": two.id, "points": 2})
    db.commit()
    assert idea.stage_id == two.id and _at(db, idea) == "inbox"
    _refused(403, "person's call", S.update_card, db, APOLLO, idea.id, {"stage_id": "Sprint 1"})
    _refused(403, "person's call", P.update_stage, db, APOLLO, b.id, "Sprint 1", {"goal": "Mine now"})
    _refused(403, "person's call", P.finish_stage, db, APOLLO, b.id)
    _refused(403, "Apollo plans sprints", P.add_stage, db, CHAT, b.id)
    assert c.stage_id != two.id


def test_an_auto_board_rolls_a_sprint_over_when_it_is_over(db):
    b = _board(db, "agile", autopilot="auto")
    one = _card(db, b, "One", stage="Sprint 1")
    two = _card(db, b, "Two", stage="Sprint 1")
    assert P.roll_sprints(db, b, APOLLO) == {"finished": None, "started": None}, "the first is a person's to start"
    P.start_stage(db, ADA, b.id)
    db.commit()
    assert P.roll_sprints(db, b, APOLLO)["finished"] is None, "it has days left"
    _done(db, one)
    run = P.active_stage(db, b)
    run.starts_on -= timedelta(days=20)
    run.ends_on = P.today() - timedelta(days=1)
    db.commit()
    got = P.roll_sprints(db, b, APOLLO)
    db.commit()
    now = P.active_stage(db, b)
    assert got["finished"] == run.id and got["started"] == now.id and two.stage_id == now.id
    assert P.waits(db, b) == []


def test_a_sprint_that_is_over_waits_on_the_person_unless_the_board_is_auto(db):
    b = _board(db, "agile")
    c = _card(db, b, "One", stage="Sprint 1")
    P.start_stage(db, ADA, b.id)
    run = P.active_stage(db, b)
    run.ends_on = P.today() - timedelta(days=2)
    db.commit()
    from routes.board_routes import needs_you
    from src.apollo.attention import _boards
    assert "is over" in P.waits(db, b)[0]["words"] and needs_you(db, b) == 1
    assert "Sprint 1 is over" in json.dumps(_boards(db, ADMIN, set()))
    assert S.view(db, ADA, b.id)["stages"][0]["late_days"] == 2
    _done(db, c)
    assert "is done" in P.waits(db, b)[0]["words"]


# ── Waterfall ───────────────────────────────────────────────────────────────

def test_a_waterfall_phase_opens_only_after_the_one_before_it(db):
    b = _board(db, "waterfall")
    assert [s.name for s in P.stages_of(db, b)] == [n for n, _d in P.PHASES]
    spec = _card(db, b, "Write it down", stage="Requirements")
    build = _card(db, b, "Build it", stage="Build", column="ready")
    _refused(409, "Start it from the board's plan", S.move_card, db, ADA, spec.id, "in_progress")
    _refused(409, "comes before Design", P.start_stage, db, ADA, b.id, "Design")
    P.start_stage(db, ADA, b.id)
    db.commit()
    assert _at(db, spec) == "ready"
    S.move_card(db, ADA, spec.id, "in_progress")
    for who in (ADA, CHAT):
        _refused(409 if who is ADA else 403, "opens when Requirements is finished" if who is ADA else "handed to it",
                 S.move_card, db, who, build.id, "in_progress")
    _refused(409, "opens when Requirements is finished", S.claim, db, CHAT, build.id)
    _refused(409, "opens when Requirements is finished", G.delegate, db, ADA, build.id)
    _refused(409, "still has 1 card open: PAN-1", P.finish_stage, db, ADA, b.id)
    _done(db, spec)
    assert "can be finished" in P.waits(db, b)[0]["words"]
    got = P.finish_stage(db, ADA, b.id)
    db.commit()
    assert got["opened"] and got["next"].name == "Design" and P.active_stage(db, b).name == "Design"
    _refused(409, "hasn't opened", S.update_card, db, ADA, _doing(db, b).id, {"stage_id": "Launch"})


def _doing(db, b):
    c = _card(db, b, "Under way", stage="Design")
    S.move_card(db, ADA, c.id, "in_progress")
    db.commit()
    return c


def test_a_late_phase_moves_the_ones_after_it_and_says_by_how_much(db):
    b = _board(db, "waterfall")
    P.start_stage(db, ADA, b.id)
    db.commit()
    before = {s["name"]: s for s in S.view(db, ADA, b.id)["stages"]}
    assert before["Launch"]["slip_days"] == 0
    run = P.active_stage(db, b)
    late = timedelta(days=int(run.days) + 4)
    for s in P.stages_of(db, b):
        s.baseline_on -= late
    run.starts_on -= late
    run.ends_on -= late
    db.commit()
    now = {s["name"]: s for s in S.view(db, ADA, b.id)["stages"]}
    assert now["Requirements"]["late_days"] == 5 and now["Launch"]["slip_days"] == 5
    assert now["Design"]["from"] > now["Requirements"]["to"]


def test_apollo_closes_no_phase_even_on_auto(db):
    b = _board(db, "waterfall", autopilot="auto")
    _refused(403, "person's call", P.start_stage, db, APOLLO, b.id)
    P.start_stage(db, ADA, b.id)
    _refused(403, "person's call", P.finish_stage, db, APOLLO, b.id)
    loose = _card(db, b, "In no phase", column="ready")
    assert pulse.startable(db, b) == [] and "isn't in a phase" in P.out_of_turn(db, b, loose)


def test_switching_the_way_of_working_keeps_what_the_other_one_had(db):
    b = _board(db, "agile")
    c = _card(db, b, "One", stage="Sprint 1")
    S.update_board(db, ADA, b.id, {"method": "waterfall"})
    db.commit()
    assert [s.kind for s in P.stages_of(db, b)] == ["phase"] * len(P.PHASES)
    assert P.shut(db, b, c) == "", "a sprint isn't a phase that hasn't opened"
    S.update_board(db, ADA, b.id, {"method": "flow"})
    assert P.stages_of(db, b) == [] and P.out_of_turn(db, b, c) == ""
    S.update_board(db, ADA, b.id, {"method": "agile"})
    db.commit()
    assert [s.name for s in P.stages_of(db, b)] == ["Sprint 1"] and c.stage_id == P.stages_of(db, b)[0].id
    _refused(403, "Only a person", S.update_board, db, APOLLO, b.id, {"method": "flow"})


# ── what the agents are told and may do ─────────────────────────────────────

def test_a_story_goes_to_its_lead_with_its_epic_and_sprint(db):
    b = _board(db, "agile")
    epic = _card(db, b, "People can sign in", kind="epic", body="Members keep asking.")
    c = _card(db, b, "Reset a password", kind="story", parent=epic.id, stage="Sprint 1")
    P.update_stage(db, ADA, b.id, "Sprint 1", {"goal": "Sign-in works end to end"})
    got = G.delegate(db, ADA, c.id, start=False, pick=lambda *a: None)
    assert "People can sign in" in got["goal"].brief and "Members keep asking." in got["goal"].brief
    assert "It is in Sprint 1" in got["goal"].brief and "Sign-in works end to end" in got["goal"].brief


def test_a_planned_story_gets_its_lead_proposed_once_it_is_ready(db):
    b = _board(db, "agile")
    got = P.plan_epic(db, CHAT, b.id, title="Sign in", stories=[
        {"title": "First", "stage": "Sprint 1"}, {"title": "Second", "stage": "Sprint 1", "after": 1},
        {"title": "Far", "stage": "Sprint 3"}])
    db.commit()
    assert [s.name for s in P.stages_of(db, b)] == ["Sprint 1", "Sprint 2", "Sprint 3"]
    assert pulse.lead_planned(db, b, pick=lambda *a: None) == []
    P.use_plan(db, ADA, got["epic"].id)
    P.start_stage(db, ADA, b.id)
    db.commit()
    assert pulse.lead_planned(db, b, pick=lambda *a: None) == [got["stories"][0].id], "the second waits on it"
    assert pulse.lead_planned(db, b, pick=lambda *a: None) == [], "once"
    assert got["stories"][0].proposal


def test_a_qa_card_is_in_the_sprint_of_the_card_it_tests(db):
    b = _board(db, "agile")
    c = _card(db, b, "One", stage="Sprint 1")
    assert _card(db, b, "QA: One", parent=c.id, source="qa").stage_id == c.stage_id


def _tool(owner, args, **kw):
    return asyncio.run(BT.board(json.dumps(args), owner=owner, **kw))


def test_the_board_tool_plans_and_reads_a_sprint_as_a_model_says_it(db):
    _board(db, "agile")
    out = _tool(ADMIN, {"action": "epic", "title": "Sign in", "stories": STORIES})
    assert out["exit_code"] == 0 and "planned as 3 stories" in out["output"] and "draft" in out["output"]
    out = _tool(ADMIN, {"action": "sprints"})
    assert "Way of working: agile" in out["output"] and "Sprint 1 (planned" in out["output"]
    out = _tool(ADMIN, {"action": "list"})
    assert "PAN-1 epic: Sign in · a plan waits for the person's yes" in out["output"]
    assert "PAN-2 [inbox] Sign in with a password · story · 3 points" in out["output"]
    out = _tool(ADMIN, {"action": "get", "card": "PAN-1"})
    assert "story PAN-2 [inbox]" in out["output"] and "Proposed lead" not in out["output"]
    out = _tool(ADMIN, {"action": "start_sprint"})
    assert out["exit_code"] == 1 and "person's call" in out["error"]


def test_every_planning_action_is_one_the_capability_gate_knows():
    from src.tool_capabilities import _ACTION_ALIASES, _PRIVATE_ACTION_READS, _PRIVATE_ACTION_WRITES
    assert set(BT.ACTIONS) == _PRIVATE_ACTION_READS["board"] | _PRIVATE_ACTION_WRITES["board"]
    assert BT.READ_ACTIONS == _PRIVATE_ACTION_READS["board"]
    assert set(_ACTION_ALIASES["board"].values()) <= set(BT.ACTIONS)


# ── the routes and the dates ────────────────────────────────────────────────

def test_the_routes_plan_start_and_finish_a_sprint(db, monkeypatch, tmp_path):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.board_routes import setup_board_routes
    manager = signed_in(monkeypatch, tmp_path / "auth")
    app = as_person(FastAPI(), ADMIN, auth_manager=manager)
    app.include_router(setup_board_routes())
    c = TestClient(app)
    b = c.post("/api/boards", json={"name": "Pantheon", "method": "agile", "sprint_days": 7}).json()
    assert b["method"] == "agile" and b["stages"][0]["days"] == 7
    sid = b["stages"][0]["id"]
    assert c.patch(f"/api/boards/{b['id']}/stages/{sid}", json={"goal": "Sign in"}).json()["stages"][0]["goal"] == "Sign in"
    card = c.post(f"/api/boards/{b['id']}/cards", json={"title": "One", "stage": sid, "points": 3,
                                                        "due": "2027-01-04"}).json()
    assert card["stage_id"] == sid and card["points"] == 3
    out = c.post(f"/api/boards/{b['id']}/stages/{sid}/start").json()
    assert out["ready"] == 1 and out["stages"][0]["state"] == "active"
    dates = c.get("/api/boards/dates?start=2026-01-01&end=2036-01-01").json()["dates"]
    assert {d["kind"] for d in dates} == {"sprint", "card"}
    out = c.post(f"/api/boards/{b['id']}/stages/{sid}/finish", json={"carry": "next"}).json()
    assert out["finished"]["carried"] == 1 and out["finished"]["next"] == "Sprint 2"
    assert c.delete(f"/api/boards/{b['id']}/stages/{out['stages'][1]['id']}").status_code == 200
    assert c.get("/api/boards/dates?start=x&end=y").status_code == 400
    bob = as_person(FastAPI(), MEMBER, auth_manager=manager)
    bob.include_router(setup_board_routes())
    c = TestClient(bob)
    assert c.post(f"/api/boards/{b['id']}/stages", json={}).status_code == 404
    assert c.get("/api/boards/dates?start=2026-01-01&end=2036-01-01").json() == {"dates": []}


def test_dates_run_from_a_cards_start_to_its_due_day_and_leave_done_ones_out(db):
    b = _board(db)
    c = _card(db, b, "Trip", starts="2027-01-02", due="2027-01-05")
    _card(db, b, "No date")
    got = P.dates_for(db, ADMIN, "2027-01-04", "2027-01-31")
    assert [(d["title"], d["from"], d["to"]) for d in got] == [("PAN-1 Trip", "2027-01-02", "2027-01-05")]
    _refused(400, "start after", S.update_card, db, ADA, c.id, {"starts": "2027-01-09"})
    db.rollback()
    _done(db, c)
    assert P.dates_for(db, ADMIN, "2027-01-04", "2027-01-31") == []
