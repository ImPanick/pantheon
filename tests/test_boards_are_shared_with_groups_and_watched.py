# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2556`. A board is shared with a group, watched, and spends the group's
budget.

Team collaboration plan, phase 5 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*): "Group grants, commenter, watchers,
mentions, assignee check, goals visible to editors, group budget for pulse
and autopilot." What these hold:

* a board is shared with a group its owner is in, and reaches that group's
  members as they are now; a group the owner isn't in is "not found";
* a commenter comments and does nothing else;
* whoever makes, comments on, claims or is handed a card watches it, and
  hears of each comment once, never of their own, and not after the board
  is unshared from them;
* a card goes only to someone on the board, and they hear of it unless they
  took it themselves;
* any editor answers and stops a card's goal, but a sealed goal is answered
  only by the person who handed the card on;
* a board that names a group spends the group's month while its owner is in
  the group: paid tokens are logged to the person, local ones never; the
  pulse and a goal's next run stop at the limit; only an admin sets it;
* the two new columns arrive on an old database, an erasure forgets what a
  person watched and keeps what was spent, and the export lists both.
"""
import inspect
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.boards import goals as G
from src.boards import service as S
from src.boards.errors import BoardRefused
from tests.helpers.signed_in import signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
CLOUD = "https://api.openai.com/v1"
LOCAL = "http://localhost:1234/v1"
ADA, BOB, CAROL, DAVE = (S.Actor(n) for n in ("ada", "bob", "carol", "dave"))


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


def _no_writer(owner, text):
    return None


def _ops(w, *members):
    """Ada's group Ops, with these members."""
    from src import groups
    gid = groups.create(w.am, "ada", "Ops")["id"]
    for name in members:
        groups.add_member(w.am, "ada", gid, name)
    return gid


def _board(w, **members):
    """Ada's board PAN with one card, shared as asked."""
    db = w.db()
    b = S.create_board(db, ADA, name="Pantheon")
    S.add_card(db, ADA, b.id, title="Renew the cert", column="ready")
    if members:
        S.update_board(db, ADA, b.id, {"members": [{"name": n, "role": r} for n, r in members.items()]})
    db.commit()
    bid = b.id
    db.close()
    _clear(w)
    return bid


def _clear(w):
    from core.database import Notification
    db = w.db()
    db.query(Notification).delete()
    db.commit()
    db.close()


def _do(w, fn):
    db = w.db()
    try:
        out = fn(db)
        db.commit()
        return out
    finally:
        db.close()


def _inbox(w, who, kind=None):
    from src import notifications
    rows = notifications.inbox(w.id(who))["items"]
    return [r["title"] for r in rows if kind is None or r["kind"] == kind]


def _role(w, actor, bid):
    def look(db):
        try:
            return S.view(db, actor, bid)["role"]
        except BoardRefused as e:
            return e.status
    return _do(w, look)


# ── a group's board ─────────────────────────────────────────────────────────

def test_a_board_is_shared_with_a_group_its_owner_is_in_and_reaches_its_members_now(world):
    from src import groups
    gid = _ops(world, "bob")
    bid = _board(world)
    _do(world, lambda db: S.update_board(db, ADA, bid, {"members": [{"group": gid, "role": "editor"}]}))
    assert _role(world, BOB, bid) == "editor"
    assert _role(world, CAROL, bid) == 404, "carol is not in Ops"
    assert _do(world, lambda db: [b.id for b in S.boards_for(db, "bob")]) == [bid]
    got = _do(world, lambda db: S.view(db, ADA, bid)["members"])
    assert got == [{"group": gid, "name": "Ops", "role": "editor"}]
    groups.add_member(world.am, "ada", gid, "carol")
    assert _role(world, CAROL, bid) == "editor", "a member who joins later reaches it"
    groups.remove_member(world.am, "ada", gid, "bob")
    assert _role(world, BOB, bid) == 404, "a member who leaves doesn't"

    assert world.am.set_privileges("carol", {"can_create_groups": True})
    night = groups.create(world.am, "carol", "Night")["id"]
    with pytest.raises(BoardRefused) as e:
        _do(world, lambda db: S.update_board(db, ADA, bid, {"members": [{"group": night, "role": "viewer"}]}))
    assert e.value.status == 404 and e.value.args[0] == "That isn't a group you're in."
    _do(world, lambda db: S.update_board(db, ADA, bid, {"members": []}))
    assert _role(world, CAROL, bid) == 404, "taking the group off reaches no one"


def test_a_group_shares_only_the_board_and_never_its_settings(world):
    gid = _ops(world, "bob")
    bid = _board(world)
    _do(world, lambda db: S.update_board(db, ADA, bid, {"members": [{"group": gid, "role": "admin"}]}))
    with pytest.raises(BoardRefused) as e:
        _do(world, lambda db: S.update_board(db, BOB, bid, {"group_id": gid}))
    assert e.value.status == 403, "naming the group that pays is the owner's"
    assert _do(world, lambda db: S.view(db, BOB, bid)["group"]) is None


# ── commenter ───────────────────────────────────────────────────────────────

def test_a_commenter_comments_and_does_nothing_else(world):
    bid = _board(world, carol="commenter", dave="viewer")
    _do(world, lambda db: S.comment(db, CAROL, "PAN-1", "Looks right to me"))
    for act in (lambda db: S.add_card(db, CAROL, bid, title="Mine"),
                lambda db: S.update_card(db, CAROL, "PAN-1", {"title": "Other"}),
                lambda db: S.move_card(db, CAROL, "PAN-1", "in_progress"),
                lambda db: S.claim(db, CAROL, "PAN-1")):
        with pytest.raises(BoardRefused) as e:
            _do(world, act)
        assert e.value.status == 403
    with pytest.raises(BoardRefused) as e:
        _do(world, lambda db: S.comment(db, DAVE, "PAN-1", "Me too"))
    assert e.value.status == 403 and "not comment on it" in e.value.args[0]
    members = _do(world, lambda db: S.view(db, ADA, bid)["members"])
    assert {"name": "carol", "role": "commenter"} in members


# ── watchers ────────────────────────────────────────────────────────────────

def test_watchers_hear_of_each_comment_once_and_never_of_their_own(world):
    bid = _board(world, bob="editor", carol="viewer")
    _do(world, lambda db: S.comment(db, BOB, "PAN-1", "On it"))
    assert _inbox(world, "ada", "comment") == ["bob commented on PAN-1: Renew the cert"], \
        "whoever made the card watches it"
    assert _inbox(world, "bob") == [], "nobody hears of their own comment"
    assert _do(world, lambda db: S.card_view(db, BOB, "PAN-1")["watching"]) is True, \
        "commenting watches the card"
    _clear(world)

    _do(world, lambda db: S.watch(db, CAROL, "PAN-1"))
    _do(world, lambda db: S.comment(db, ADA, "PAN-1", "@bob can you check the date?"))
    assert _inbox(world, "bob") == ["ada mentioned you on PAN-1: Renew the cert"], \
        "a mention is not told twice as a comment"
    assert _inbox(world, "carol", "comment") == ["ada commented on PAN-1: Renew the cert"], \
        "a viewer may watch"
    assert _do(world, lambda db: S.card_view(db, ADA, "PAN-1")["watchers"]) == 3
    _clear(world)

    _do(world, lambda db: S.watch(db, CAROL, "PAN-1", on=False))
    _do(world, lambda db: S.update_board(db, ADA, bid, {"members": [{"name": "carol", "role": "viewer"}]}))
    _do(world, lambda db: S.comment(db, ADA, "PAN-1", "Done"))
    assert _inbox(world, "carol") == [], "stopped watching, stops hearing"
    assert _inbox(world, "bob") == [], "unshared from the board, stops hearing though still watching"
    with pytest.raises(BoardRefused):
        _do(world, lambda db: S.watch(db, S.Actor("ada", agent="apollo"), "PAN-1"))


def test_a_rolled_back_comment_tells_no_watcher(world):
    _board(world, bob="editor")
    db = world.db()
    S.comment(db, BOB, "PAN-1", "Never mind")
    db.rollback()
    db.close()
    assert _inbox(world, "ada") == []


# ── who holds a card ────────────────────────────────────────────────────────

def test_a_card_goes_only_to_someone_on_the_board_and_they_hear_of_it(world):
    gid = _ops(world, "carol")
    bid = _board(world, bob="editor")
    with pytest.raises(BoardRefused) as e:
        _do(world, lambda db: S.add_card(db, ADA, bid, title="Rotate keys", assignee="dave"))
    assert e.value.status == 409 and "isn't on this board" in e.value.args[0]
    _do(world, lambda db: S.add_card(db, ADA, bid, title="Rotate keys", assignee="bob"))
    assert _inbox(world, "bob", "assigned") == ["ada handed you PAN-2: Rotate keys"]
    assert _do(world, lambda db: S.card_view(db, BOB, "PAN-2")["watching"]) is True
    _clear(world)

    _do(world, lambda db: S.claim(db, BOB, "PAN-1"))
    assert _inbox(world, "bob") == [], "taking a card yourself tells you nothing"
    assert _do(world, lambda db: S.card_view(db, BOB, "PAN-1")["watching"]) is True

    _do(world, lambda db: S.update_board(db, ADA, bid, {"members": [{"name": "bob", "role": "editor"},
                                                                      {"group": gid, "role": "editor"}]}))
    assert _do(world, lambda db: S.card_view(db, ADA, "PAN-1")["assignable"]) == ["ada", "bob", "carol"]
    assert _do(world, lambda db: S.card_view(db, BOB, "PAN-1")["assignable"]), "an editor hands cards on"
    _do(world, lambda db: S.update_card(db, ADA, "PAN-1", {"assignee": "carol"}))
    assert _inbox(world, "carol", "assigned") == ["ada handed you PAN-1: Renew the cert"], \
        "a member of a group on the board may hold a card"

    _do(world, lambda db: S.update_board(db, ADA, bid, {"members": []}))
    _do(world, lambda db: S.update_card(db, ADA, "PAN-1", {"assignee": "carol", "title": "Renew it"}))
    with pytest.raises(BoardRefused):
        _do(world, lambda db: S.update_card(db, ADA, "PAN-1", {"assignee": "bob"}))


# ── a card's goal, for every editor ─────────────────────────────────────────

def _waiting_goal(w, question="Which registrar?"):
    from src.apollo import tasks as T

    def make(db):
        got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
        T.set_state(got["goal"], "needs_you", question=question)
        return got["goal"].id
    return _do(w, make)


def test_any_editor_answers_and_stops_a_goal_and_a_sealed_one_is_its_owners(world):
    from core.database import ApolloTask
    _board(world, bob="editor", carol="viewer")
    gid = _waiting_goal(world)
    seen = _do(world, lambda db: S.card_view(db, CAROL, "PAN-1")["goal"])
    assert seen["question"] == "Which registrar?", "everyone on the board sees the goal"
    with pytest.raises(BoardRefused) as e:
        _do(world, lambda db: G.answer(db, CAROL, "PAN-1", "Namecheap"))
    assert e.value.status == 403
    _do(world, lambda db: G.answer(db, BOB, "PAN-1", "Namecheap"))
    state, owner, step = _do(world, lambda db: (lambda t: (t.state, t.owner, t.next_step))(db.get(ApolloTask, gid)))
    assert state == "working" and owner == "ada"
    assert "bob answered on the board: Namecheap" in step

    def seal(db):
        from src.apollo import tasks as T
        t = db.get(ApolloTask, gid)
        t.sealed = True
        T.set_state(t, "needs_you", question="Renew for two years?")
    _do(world, seal)
    with pytest.raises(BoardRefused) as e:
        _do(world, lambda db: G.answer(db, BOB, "PAN-1", "Yes"))
    assert e.value.status == 403 and "sealed" in e.value.args[0]
    from src.apollo.runs import STOPPED
    _do(world, lambda db: G.stop(db, BOB, "PAN-1"))
    stopped = _do(world, lambda db: [e for e in S.events_since(db, ADA, _bid_of(db), 0)["events"]
                                     if e["kind"] == "stopped"])
    assert len(stopped) == 1 and stopped[0]["actor"] == "bob", "any editor stops it"
    assert STOPPED


def _bid_of(db):
    from core.database import Board
    return db.query(Board.id).filter(Board.key == "PAN").scalar()


# ── the group's budget ──────────────────────────────────────────────────────

def _spend(w, gid_goal, tokens, url):
    from core.database import ApolloTask
    from src.apollo import runs
    _do(w, lambda db: runs._charge(db, db.get(ApolloTask, gid_goal), tokens, url))


def test_a_group_board_spends_the_groups_month_and_logs_who_it_was_for(world, monkeypatch):
    from core.database import ApolloTask, Board
    from src import group_budget, groups
    from src.boards import pulse
    import src.agents.runtime as runtime
    monkeypatch.setattr(runtime, "max_concurrent", lambda: 4)
    monkeypatch.setattr(runtime, "agent_runs_running", lambda db: 0)

    gid = _ops(world, "bob")
    with pytest.raises(groups.GroupRefused) as e:
        groups.update(world.am, "bob", gid, budget_tokens=1000)
    assert e.value.status == 403 and e.value.sentence == "Only an admin sets a group's budget."
    groups.update(world.am, "ada", gid, budget_tokens=1000, as_admin=True)
    bid = _board(world)
    _do(world, lambda db: S.update_board(db, ADA, bid, {"group_id": gid}))
    assert _do(world, lambda db: S.view(db, ADA, bid)["group"]) == {"id": gid, "name": "Ops", "spending": True}
    goal = _waiting_goal(world)

    _spend(world, goal, 600, CLOUD)
    _spend(world, goal, 5000, LOCAL)
    assert _do(world, lambda db: group_budget.spent(db, gid)) == 600, "a local model is never counted"
    assert _do(world, lambda db: pulse.room(db, db.get(Board, bid))["free"]) > 0
    _spend(world, goal, 400, CLOUD)
    room = _do(world, lambda db: pulse.room(db, db.get(Board, bid)))
    assert room["free"] == 0 and room["why"].startswith("The group Ops has used its 1,000 tokens")
    ok, why = _do(world, lambda db: group_budget.may_spend(db, db.get(ApolloTask, goal), CLOUD))
    assert not ok and "An admin can raise its budget" in why
    assert _do(world, lambda db: group_budget.may_spend(db, db.get(ApolloTask, goal), LOCAL)) == (True, "")

    summary = groups.view(world.am, "ada", gid)["budget"]
    assert summary["budget_tokens"] == 1000 and summary["spent_tokens"] == 1000
    assert summary["by_person"] == [{"username": "ada", "display_name": "ada", "former": False,
                                     "tokens": 1000}]
    assert "budget" not in groups.view(world.am, "bob", gid), "a plain member doesn't see the spend"

    groups.update(world.am, "ada", gid, budget_tokens=None, as_admin=True)
    assert _do(world, lambda db: pulse.room(db, db.get(Board, bid))["free"]) > 0, "no cap, no stop"
    groups.update(world.am, "ada", gid, budget_tokens=1000, as_admin=True)
    groups.add_member(world.am, "ada", gid, "carol", "owner")
    groups.remove_member(world.am, "ada", gid, "ada")
    assert _do(world, lambda db: pulse.room(db, db.get(Board, bid))["free"]) > 0, \
        "an owner who left spends no group's budget"
    assert _do(world, lambda db: S.view(db, ADA, bid)["group"])["spending"] is False


def test_a_budget_is_checked_and_its_change_is_on_the_access_audit():
    from src import events, group_budget
    assert "group_budget" in events.ACCESS_AUDIT_ACTIONS
    assert group_budget.check_budget(None) is None and group_budget.check_budget("2500") == 2500
    for bad in (-1, "lots", True):
        with pytest.raises(group_budget.BudgetRefused):
            group_budget.check_budget(bad)
    assert group_budget.check_budget(10 ** 20) == group_budget.BUDGET_MAX


def test_each_place_a_run_is_paid_for_charges_the_group_and_its_next_run_asks_first():
    from src.apollo import runs
    prepare = inspect.getsource(runs.prepare)
    assert "group_budget.may_spend(db, root, endpoint_url)" in prepare
    src = inspect.getsource(runs)
    import re
    assert len(re.findall(r"^\s+_charge\(db, task, ", src, re.M)) == 4, \
        "the unheard answer, the run of a goal closed meanwhile, the report and each stretch of a run"
    assert len(re.findall(r"B\.charge\(", src)) == 2, "only `_charge` charges a goal"
    assert "group_budget.room" in inspect.getsource(__import__("src.boards.pulse", fromlist=["room"]).room)


# ── the database, erasure and the export ────────────────────────────────────

def test_the_new_columns_arrive_on_an_old_database(tmp_path):
    from sqlalchemy import create_engine, inspect as sa_inspect, text
    from core.database import _migrate_add_collab_board_columns
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE boards (id VARCHAR(36) PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE groups (id VARCHAR(36) PRIMARY KEY)"))
    _migrate_add_collab_board_columns(engine)
    _migrate_add_collab_board_columns(engine)
    cols = {t: {c["name"] for c in sa_inspect(engine).get_columns(t)} for t in ("boards", "groups")}
    assert "group_id" in cols["boards"] and "budget_tokens" in cols["groups"]
    engine.dispose()


def test_an_erasure_forgets_watching_and_keeps_spend_and_the_export_lists_both(world):
    from core.database import GroupSpend
    from src import group_budget
    gid = _ops(world, "bob")
    bid = _board(world, bob="editor")
    _do(world, lambda db: S.update_board(db, ADA, bid, {"group_id": gid}))
    _do(world, lambda db: S.comment(db, BOB, "PAN-1", "Watching this"))
    goal = _waiting_goal(world)
    _spend(world, goal, 300, CLOUD)
    assert S.watching_export(world.id("bob")) == [
        {"card": "PAN-1", "title": "Renew the cert", "board": "Pantheon",
         "since": S.watching_export(world.id("bob"))[0]["since"]}]
    assert [r["tokens"] for r in group_budget.export_for(world.id("ada"))] == [300]
    assert S.forget_watching(world.id("bob")) == 1
    assert S.watching_export(world.id("bob")) == []
    assert _do(world, lambda db: db.query(GroupSpend).count()) == 1

    erase = (ROOT / "routes" / "auth_routes.py").read_text()
    erase = erase[erase.index("def _erase_deleted"):][:6000]
    assert "forget_watching(account_id)" in erase and "GroupSpend" not in erase
    export = (ROOT / "src" / "account_data.py").read_text()
    assert "database/board_watching.json" in export and "database/group_spend.json" in export
    assert "_export_board_collab(" in export


# ── the routes and the pages ────────────────────────────────────────────────

def test_the_routes_and_the_pages_are_wired():
    from src import notifications
    assert {"assigned", "comment"} <= set(dict(notifications.KINDS) if isinstance(
        notifications.KINDS, dict) else notifications.KINDS)
    boards = (ROOT / "routes" / "board_routes.py").read_text()
    assert '@router.post("/cards/{card_id}/watch")' in boards
    view = (ROOT / "static" / "js" / "boardsView.js").read_text()
    assert "/watch" in view and "c.assignable" in view and "group_id" in view
    html = (ROOT / "static" / "index.html").read_text()
    js = (ROOT / "static" / "js" / "groups.js").read_text()
    for el in ("groups-page-budget", "groups-page-budget-tokens", "groups-page-budget-go", "groups-page-spend"):
        assert f'id="{el}"' in html and el in js
    assert "budget_tokens" in (ROOT / "routes" / "group_routes.py").read_text()


needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


@needs_node
def test_the_board_page_ranks_a_commenter_between_viewer_and_editor():
    script = ("import * as M from './static/js/boardsModel.js';\n"
              "console.log(JSON.stringify([M.ROLES, M.may('commenter', 'commenter'),"
              " M.may('commenter', 'editor'), M.may('viewer', 'commenter'), M.may('editor', 'commenter')]));")
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == [["viewer", "commenter", "editor", "admin"], True, False, False, True]
