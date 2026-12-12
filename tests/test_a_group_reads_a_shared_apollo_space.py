# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2567`. A person shares an Apollo space with a group and hands its goals
to the group's members.

Team collaboration plan, phase 9 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*): "Personal Apollo stays personal. Add group
spaces: owned by a group, readable by its members, with the same read-only
grants and airgaps spaces have now. A goal can be filed into a group space
and handed off to a group member." What these hold:

* a space is shared with one group its keeper is in, and every member hears
  of it and reads its goals and open notes; anyone else finds no such space;
* a sealed goal is never shown, and an airgapped space can't be shared;
  airgapping or deleting a group space ends the share;
* the keeper hands a goal to a member, who hears of it; the member answers,
  stops and closes it; the hand-off and the take-back are on the access
  audit; nobody else can act on it, and a moved goal comes back;
* what a handed goal spends on a paid model counts against the group,
  logged to the member it was handed to;
* the column arrives on an old database, an erasure and an export know of
  hand-offs, and the share has words in the access review.
"""
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.apollo import group_spaces as GS
from src.apollo import spaces as S
from src.apollo import tasks as T
from src.apollo.errors import ApolloRefused
from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
CLOUD = "https://api.openai.com/v1"
LOCAL = "http://localhost:1234/v1"
NO_FIT = lambda owner, text: None  # noqa: E731


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    from src import web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    yield SimpleNamespace(db=SessionLocal, am=manager, id=manager.account_id)
    engine.dispose()


def _do(w, fn):
    db = w.db()
    try:
        out = fn(db)
        db.commit()
        return out
    finally:
        db.close()


def _ops(w, *members):
    from src import groups
    gid = groups.create(w.am, "ada", "Ops")["id"]
    for name in members:
        groups.add_member(w.am, "ada", gid, name)
    return gid


def _space(w, name="Launch"):
    return _do(w, lambda db: S.create(db, "ada", name).id)


def _goal(w, sid, title="Renew the cert", **kw):
    return _do(w, lambda db: T.create(db, "ada", title=title, pick=NO_FIT, space_id=sid, **kw).id)


def _shared(w, *members):
    gid = _ops(w, *members)
    sid = _space(w)
    _do(w, lambda db: GS.share(db, "ada", sid, gid))
    return gid, sid


def _inbox(w, name):
    from src import notifications
    return [i["title"] for i in notifications.inbox(w.id(name))["items"]]


def _refused(fn, status=None):
    with pytest.raises(ApolloRefused) as e:
        fn()
    if status is not None:
        assert e.value.status == status
    return e.value


# ── sharing a space ─────────────────────────────────────────────────────────

def test_a_member_reads_the_space_and_a_stranger_finds_nothing(world):
    gid, sid = _shared(world, "bob")
    open_goal = _goal(world, sid)
    sealed = _goal(world, sid, title="Private budget line")
    _do(world, lambda db: setattr(T.get(db, "ada", sealed), "sealed", True))
    assert _do(world, lambda db: GS.shared_with(db, "ada", sid)) == \
        {"group": {"id": gid, "name": "Ops"}, "sealed": False}
    assert any("Launch" in t for t in _inbox(world, "bob")), "a member hears of the share"

    seen = _do(world, lambda db: GS.view(db, "bob", sid))
    assert seen["keeper"] == "ada" and seen["mine"] is False and seen["group"]["name"] == "Ops"
    assert [g["id"] for g in seen["goals"]] == [open_goal], "a sealed goal is never shown"
    assert seen["members"] == [], "only the keeper sees who to hand a goal to"
    assert _do(world, lambda db: GS.view(db, "ada", sid))["members"] == ["bob"]
    listed = _do(world, lambda db: GS.reachable(db, "bob"))["spaces"]
    assert [(s["id"], s["group"], s["for_me"]) for s in listed] == [(sid, "Ops", 0)]
    assert _do(world, lambda db: GS.reachable(db, "ada"))["spaces"] == [], "not one's own"

    _refused(lambda: _do(world, lambda db: GS.view(db, "carol", sid)), 404)
    assert _do(world, lambda db: GS.reachable(db, "carol"))["spaces"] == []
    _refused(lambda: _do(world, lambda db: GS.share(db, "bob", sid, gid)), 404)


def test_a_space_goes_to_one_group_the_keeper_is_in(world):
    from src import groups
    gid, sid = _shared(world, "bob")
    other = groups.create(world.am, "ada", "Sales")["id"]
    groups.add_member(world.am, "ada", other, "carol", "owner")
    groups.remove_member(world.am, "ada", other, "ada")
    _refused(lambda: _do(world, lambda db: GS.share(db, "ada", sid, other)), 409)
    lone = _space(world, "Elsewhere")
    _refused(lambda: _do(world, lambda db: GS.share(db, "ada", lone, other)))
    _do(world, lambda db: GS.unshare(db, "ada", sid))
    assert _do(world, lambda db: GS.shared_with(db, "ada", sid))["group"] is None
    _refused(lambda: _do(world, lambda db: GS.view(db, "bob", sid)), 404)


def test_an_airgap_shares_nothing_and_ends_a_share(world):
    gid = _ops(world, "bob")
    sealed = _space(world, "Vault")
    _do(world, lambda db: S.set_airgap(db, "ada", sealed, True))
    e = _refused(lambda: _do(world, lambda db: GS.share(db, "ada", sealed, gid)), 409)
    assert e.sentence == GS.SEALED

    sid = _space(world)
    _do(world, lambda db: GS.share(db, "ada", sid, gid))
    goal = _goal(world, sid)
    _do(world, lambda db: GS.hand_off(db, "ada", goal, "bob"))
    _do(world, lambda db: S.set_airgap(db, "ada", sid, True))
    assert _do(world, lambda db: GS.shared_with(db, "ada", sid)) == {"group": None, "sealed": True}
    assert _do(world, lambda db: T.get(db, "ada", goal).handed_to_id) is None
    _refused(lambda: _do(world, lambda db: GS.view(db, "bob", sid)), 404)

    other = _space(world, "Next")
    _do(world, lambda db: GS.share(db, "ada", other, gid))
    _do(world, lambda db: S.remove(db, "ada", other))
    assert _do(world, lambda db: GS.reachable(db, "bob"))["spaces"] == [], "deleting ends the share"


# ── handing a goal off ──────────────────────────────────────────────────────

def test_the_keeper_hands_a_goal_to_a_member_who_hears_of_it(world):
    from src import events
    gid, sid = _shared(world, "bob")
    goal = _goal(world, sid)
    row = _do(world, lambda db: GS.hand_off(db, "ada", goal, "bob"))
    assert row["handed_to"] == "bob" and row["for_me"] is False
    assert any("handed you the goal Renew the cert" in t for t in _inbox(world, "bob"))
    assert _do(world, lambda db: GS.reachable(db, "bob"))["spaces"][0]["for_me"] == 1
    assert _do(world, lambda db: GS.view(db, "bob", sid))["goals"][0]["for_me"] is True

    _refused(lambda: _do(world, lambda db: GS.hand_off(db, "ada", goal, "dave")), 409)
    _refused(lambda: _do(world, lambda db: GS.hand_off(db, "ada", goal, "ada")))
    _refused(lambda: _do(world, lambda db: GS.hand_off(db, "bob", goal, "bob")), 404)
    lone = _goal(world, None, title="Not shared")
    _refused(lambda: _do(world, lambda db: GS.hand_off(db, "ada", lone, "bob")), 409)

    _do(world, lambda db: GS.hand_off(db, "ada", goal, ""))
    actions = [r["action"] for r in events.access_audit_rows(group_id=gid)]
    assert "goal_handed" in actions and "goal_taken_back" in actions
    _refused(lambda: _do(world, lambda db: GS.act(db, "bob", goal, "done")), 404)


def test_the_member_answers_stops_and_closes_it_as_the_keepers_goal(world):
    gid, sid = _shared(world, "bob", "carol")
    goal = _goal(world, sid)
    _do(world, lambda db: T.set_state(T.get(db, "ada", goal), "needs_you", question="Which domain?"))
    _do(world, lambda db: GS.hand_off(db, "ada", goal, "bob"))

    _refused(lambda: _do(world, lambda db: GS.act(db, "carol", goal, "answer", "x")), 404)
    _refused(lambda: _do(world, lambda db: GS.act(db, "bob", goal, "delete")))
    _refused(lambda: _do(world, lambda db: GS.act(db, "bob", goal, "answer", "")))
    out = _do(world, lambda db: GS.act(db, "bob", goal, "answer", "getpantheon.ai"))
    assert out["_keeper"] == "ada" and out["runs"] == [], "no lead, nothing to run"
    assert _do(world, lambda db: T.get(db, "ada", goal).next_step).endswith("bob answered: getpantheon.ai")

    _do(world, lambda db: GS.act(db, "bob", goal, "stop"))
    assert _do(world, lambda db: T.get(db, "ada", goal).state) == "needs_you"
    _do(world, lambda db: GS.act(db, "bob", goal, "done", "Renewed for a year"))
    closed = _do(world, lambda db: (lambda t: (t.state, t.outcome))(T.get(db, "ada", goal)))
    assert closed == ("done", "bob: Renewed for a year")
    _refused(lambda: _do(world, lambda db: GS.act(db, "bob", goal, "start")), 409)


def test_a_member_who_leaves_and_a_moved_goal_lose_the_hand_off(world):
    from src import groups
    gid, sid = _shared(world, "bob")
    goal = _goal(world, sid)
    _do(world, lambda db: GS.hand_off(db, "ada", goal, "bob"))
    groups.remove_member(world.am, "ada", gid, "bob")
    _refused(lambda: _do(world, lambda db: GS.act(db, "bob", goal, "done")), 404)

    home = _space(world, "Home")
    _do(world, lambda db: T.move(db, "ada", T.get(db, "ada", goal), home))
    assert _do(world, lambda db: T.get(db, "ada", goal).handed_to_id) is None


# ── the group's budget ──────────────────────────────────────────────────────

def test_a_handed_goal_spends_the_groups_month_logged_to_the_member(world):
    from core.database import ApolloTask, GroupSpend
    from src import group_budget, groups
    from src.apollo import runs
    gid, sid = _shared(world, "bob")
    groups.update(world.am, "ada", gid, budget_tokens=1000, as_admin=True)
    goal = _goal(world, sid)
    _do(world, lambda db: runs._charge(db, db.get(ApolloTask, goal), 300, CLOUD))
    _do(world, lambda db: GS.hand_off(db, "ada", goal, "bob"))
    _do(world, lambda db: runs._charge(db, db.get(ApolloTask, goal), 700, CLOUD))
    _do(world, lambda db: runs._charge(db, db.get(ApolloTask, goal), 5000, LOCAL))
    rows = _do(world, lambda db: [(r.account_id, r.tokens, r.source, r.ref)
                                  for r in db.query(GroupSpend).order_by(GroupSpend.tokens).all()])
    assert rows == [(world.id("ada"), 300, "space", sid), (world.id("bob"), 700, "space", sid)]
    ok, why = _do(world, lambda db: group_budget.may_spend(db, db.get(ApolloTask, goal), CLOUD))
    assert not ok and "An admin can raise its budget" in why
    assert _do(world, lambda db: group_budget.may_spend(db, db.get(ApolloTask, goal), LOCAL)) == (True, "")


# ── what's around it ────────────────────────────────────────────────────────

def test_an_erasure_and_an_export_know_of_hand_offs(world):
    gid, sid = _shared(world, "bob")
    goal = _goal(world, sid)
    _do(world, lambda db: GS.hand_off(db, "ada", goal, "bob"))
    out = GS.export_for(world.id("bob"))
    assert [g["title"] for g in out] == ["Renew the cert"]
    json.dumps(out)
    assert GS.forget_account(world.id("bob")) == 1
    assert GS.export_for(world.id("bob")) == []

    erase = (ROOT / "routes" / "auth_routes.py").read_text()
    assert "group_spaces import forget_account" in erase
    export = (ROOT / "src" / "account_data.py").read_text()
    assert "goals_handed_to_me.json" in export


def test_the_share_has_words_and_the_column_reaches_an_old_database(world, tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from core.database import _migrate_add_goal_handoff_column
    from src import access, events, notifications
    assert access.KIND_WORDS["space"] == "Apollo space"
    assert "goal" in notifications.KINDS
    assert {"goal_handed", "goal_taken_back"} <= set(events.ACCESS_AUDIT_ACTIONS)
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE apollo_tasks (id VARCHAR PRIMARY KEY, title TEXT)"))
    _migrate_add_goal_handoff_column(engine)
    _migrate_add_goal_handoff_column(engine)
    assert "handed_to_id" in {c["name"] for c in inspect(engine).get_columns("apollo_tasks")}
    engine.dispose()


def test_the_routes_and_the_pane_carry_it(world):
    routes = (ROOT / "routes" / "apollo_routes.py").read_text()
    for path in ('"/spaces/{space_id}/group"', '"/group-spaces"', '"/group-spaces/{space_id}"',
                 '"/tasks/{task_id}/hand-off"', '"/handed/{task_id}/{action}"'):
        assert path in routes, path
    pane = (ROOT / "static" / "js" / "apolloPane.js").read_text()
    assert "/api/apollo/group-spaces" in pane and "/hand-off" in pane and "/api/apollo/handed/" in pane
