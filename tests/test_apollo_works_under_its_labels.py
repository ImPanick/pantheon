# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2429`: Apollo works under the labels of what it reads.

Phase 7 of the chat tags and labels plan (decision 13). Apollo acts for one
person, so it may open that person's labeled chats and goals, but only through
`src/apollo/label_scope.py`: the read must be the owner's, a missing strict key
keeps it closed, the read is audited, and the run takes on the labels. From
then on its chat is raised and sealed, its policy keeps it apart, its route
guard holds model calls to the labels' locality (a cloud call needs the
provider named first), Brain and the notebook refuse its writes, a goal it
makes carries the labels into a labeled chat of its own with its words sealed,
every lead and teammate inherits them, a goal's run never widens them, and a
provider cache key never mixes a labeled run with an unlabeled one.

Driven: the real modules over a real SQLite file; the scheduler's run door
with the agent loop stood in for.
"""
from __future__ import annotations

import asyncio
import json
import sqlite3
import sys
import types

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.models import ChatMessage
from src import label_crypto

SECRET = "my blood pressure is 150 over 95"


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import core.session_manager as smod
    import src.chat_vector as cv
    import src.session_search as ss
    try:
        import python_multipart  # noqa: F401
    except ImportError:
        stub = types.ModuleType("python_multipart")
        stub.__version__ = "0.0.20"
        monkeypatch.setitem(sys.modules, "python_multipart", stub)
    path = tmp_path / "app.db"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    cdb._migrate_add_label_columns(engine)
    monkeypatch.setattr(cdb, "DATABASE_URL", f"sqlite:///{path}")
    cdb._migrate_chat_messages_fts()
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    for mod in (smod, cv, ss):
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", factory)
    monkeypatch.setattr(label_crypto, "_app_key", lambda: b"test-app-key-" * 4)
    monkeypatch.setattr("src.apollo.goal_lead.write", lambda *a, **k: None)
    label_crypto.forget_cached_keys()
    sm = smod.SessionManager.__new__(smod.SessionManager)
    sm.sessions = {}
    import src.ai_interaction as ai
    monkeypatch.setattr(ai, "get_session_manager", lambda: sm, raising=False)

    def labeled(sid, labels, owner="alice", text_=SECRET):
        sm.create_session(sid, "Doctor visit", "http://localhost", "m", owner=owner, labels=labels)
        sm.add_message(sid, ChatMessage("user", text_))
        return sid

    def apollo_chat(owner="alice", sid="apollo-a"):
        sm.create_session(sid, "Apollo", "http://localhost:1234/v1", "m", owner=owner)
        db = factory()
        db.add(cdb.CrewMember(id=f"crew-{owner}", owner=owner, name="Apollo", session_id=sid,
                              is_default_assistant=True))
        db.commit()
        db.close()
        return sid

    def chat_row(sid):
        db = factory()
        try:
            r = db.query(cdb.Session).filter(cdb.Session.id == sid).first()
            return (r.label_set, r.sealed) if r is not None else None
        finally:
            db.close()

    def raw(sql, *args):
        con = sqlite3.connect(str(path))
        try:
            return con.execute(sql, args).fetchall()
        finally:
            con.close()

    def set_label(key, **cols):
        db = factory()
        row = db.query(cdb.SensitivityLabel).filter(cdb.SensitivityLabel.key == key).first()
        if row is None:
            from src.label_policy import usable_labels
            usable_labels(db, [key])
            db.commit()
            row = db.query(cdb.SensitivityLabel).filter(cdb.SensitivityLabel.key == key).first()
        for k, v in cols.items():
            setattr(row, k, v)
        db.commit()
        db.close()

    yield types.SimpleNamespace(db=factory, sm=sm, labeled=labeled, apollo_chat=apollo_chat,
                                chat_row=chat_row, raw=raw, set_label=set_label)
    label_crypto.forget_cached_keys()


def _read(owner, sid):
    from src.agent_tools import session_tools
    return session_tools._read_chat_page(owner, sid, 1)


def _audit():
    from src.events import label_audit_rows
    return label_audit_rows()


def test_apollo_read_runs_under_label_policy(world):
    from src.apollo import label_scope as LS
    from src.nobody_mode import current_policy
    from src.route_locality import current_guard
    sid = world.labeled("c1", ["health"])
    home = world.apollo_chat()
    # Outside an Apollo run a labeled chat stays closed to the reader.
    from src.agent_tools import session_tools
    assert _read("alice", sid)["error"] == session_tools.LABELED_CHAT
    with LS.scope("alice", home) as run:
        assert current_policy().cross_chat_tools and current_guard() is None
        page = _read("alice", sid)
        assert "error" not in page and SECRET in json.dumps(page)
        assert run.labels == {"health"} and run.widened
        # The run is now held as the labeled chat is: kept apart, guarded.
        assert not current_policy().cross_chat_tools
        assert current_guard() is not None and current_guard().label_set == "health"
        # And the cross-chat tools that write elsewhere are refused mid-turn.
        from src.tool_execution import HELD_BY_LABELS_ELSEWHERE, _held_by_labels
        assert _held_by_labels("send_to_session") == HELD_BY_LABELS_ELSEWHERE
    # Apollo's own chat was raised: it holds the label, sealed, set by Apollo.
    assert world.chat_row(home) == ("health", True)
    assert world.raw("SELECT set_by FROM session_labels WHERE session_id = ?", home) == [("apollo",)]
    assert world.sm.sessions[home].label_set == "health"
    # Outside the run nothing is held any more.
    assert current_guard() is None and LS.current() is None


def test_apollo_output_inherits_labels(world):
    from src.apollo import label_scope as LS
    from src.apollo import tasks as T
    from src.apollo.tool import _do
    sid = world.labeled("c2", ["health"])
    home = world.apollo_chat()
    with LS.scope("alice", home):
        _read("alice", sid)
        db = world.db()
        out, _run = _do(db, "alice", {"action": "create_task", "title": "Follow up on the visit",
                                      "brief": f"Book a recheck: {SECRET}", "start": False})
        db.commit()
        tid = out["task"]["id"]
        db.close()
    db = world.db()
    task = T.get(db, "alice", tid)
    assert task.label_set == "health" and task.session_id
    goal_chat = task.session_id
    assert task.brief == f"Book a recheck: {SECRET}"   # the owner reads it
    db.close()
    # The goal has a labeled chat of its own, and its brief is sealed at rest.
    assert world.chat_row(goal_chat) == ("health", True)
    stored = world.raw("SELECT brief, sealed FROM apollo_tasks WHERE id = ?", tid)[0]
    assert stored[1] == 1 and "150" not in str(stored[0])
    # Its progress and the team's messages are sealed under the same chat.
    db = world.db()
    p = cdb.ApolloProgress(task_id=tid, owner="alice", plan="- [ ] call the clinic about 150 over 95")
    db.add(p)
    db.commit()
    db.close()
    row = world.raw("SELECT plan, sealed FROM apollo_progress WHERE task_id = ?", tid)[0]
    assert row[1] == 1 and "150" not in str(row[0])
    db = world.db()
    assert "150 over 95" in db.query(cdb.ApolloProgress).filter_by(task_id=tid).first().plan
    db.close()
    # The person's pane sees the goal with its labels; a model's list outside
    # a run doesn't list it at all.
    db = world.db()
    assert [t.id for t in T.list_for(db, "alice", cleared="*")] == [tid]
    assert T.list_for(db, "alice") == []
    d = T.to_dict(T.get(db, "alice", tid))
    assert d["label_set"] == "health" and [x["name"] for x in d["labels"]] == ["Health"]
    db.close()


def test_apollo_labeled_content_never_reaches_brain_or_space_memory(world, monkeypatch):
    from src.apollo import label_scope as LS
    from src.apollo import knows, tasks as T
    from src.apollo.chat import SEALED_LINE, post_line
    from src.apollo.errors import ApolloRefused
    from src.apollo.tool import _do
    monkeypatch.setattr(knows, "remember", lambda *a, **k: pytest.fail("Brain was written"))
    world.set_label("health", label_memory=False)
    sid = world.labeled("c3", ["health"])
    home = world.apollo_chat()
    with LS.scope("alice", home):
        _read("alice", sid)
        db = world.db()
        for action in ({"action": "remember", "text": SECRET}, {"action": "note", "text": SECRET},
                       {"action": "confirm", "id": "x"}, {"action": "nudge_voice", "toward": "warm"}):
            with pytest.raises(ApolloRefused) as no:
                _do(db, "alice", action)
            assert "Health" in no.value.sentence and "not kept" in no.value.sentence
        db.close()
    # With label-private memory on, a line Apollo keeps goes there, never to Brain.
    world.set_label("health", label_memory=True)
    with LS.scope("alice", home, label_set="health"):
        db = world.db()
        out, _ = _do(db, "alice", {"action": "remember", "text": "rechecks are on Tuesdays"})
        db.commit()
        db.close()
        assert "apart from Brain" in out["output"]
    from src.label_memory import _open_all
    db = world.db()
    assert [t for _i, _s, t, _c in _open_all(db, "alice", "health")] == ["rechecks are on Tuesdays"]
    db.close()
    # A line about a labeled goal never lands whole in a chat without its labels.
    db = world.db()
    t = T.create(db, "alice", title="Recheck", brief=SECRET, labels=["health"])
    db.commit()
    tid = t.id
    db.close()
    world.apollo_chat(owner="bob", sid="apollo-b")   # a plain Apollo chat to land in

    class _Sm:
        added = []

        def add_message(self, sid_, m):
            self.added.append((sid_, m.content))
    sm = _Sm()
    db = world.db()
    crew = db.query(cdb.CrewMember).filter_by(owner="alice").first()
    crew.session_id = "apollo-b2"
    db.add(cdb.Session(id="apollo-b2", name="Apollo", endpoint_url="", model="", owner="alice"))
    db.commit()
    db.close()
    assert post_line(sm, "alice", f"Done: Recheck. {SECRET}", {"apollo_task_id": tid})
    assert sm.added == [("apollo-b2", SEALED_LINE.format(title="Recheck", names="Health"))]


def test_apollo_spawned_lead_and_agent_inherit_labels(world, monkeypatch):
    from src.apollo import label_scope as LS
    from src.apollo import runs, tasks as T
    from src.apollo.errors import ApolloRefused
    from src.nobody_mode import current_policy
    from src.route_locality import current_guard
    db = world.db()
    goal = T.create(db, "alice", title="Plan the treatment", brief=SECRET, labels=["health"])
    db.commit()
    child = T.create(db, "alice", title="Find a clinic", brief="near home", parent_id=goal.id)
    db.commit()
    assert child.label_set == "health" and child.session_id not in (None, goal.session_id)
    assert world.chat_row(child.session_id) == ("health", True)
    # A hire's inputs are kept plain, so a labeled goal fills them from its title.
    manifest = types.SimpleNamespace(name="Lead", inputs=[{"key": "goal", "kind": "long_text",
                                                           "label": "Goal"}])
    assert runs.inputs_for(manifest, goal) == {"goal": "Plan the treatment"}
    goal_chat, goal_id = goal.session_id, goal.id
    db.close()
    # A different-labeled run can't hang work under it (no write down).
    other = world.labeled("fin", ["financial"])
    db = world.db()
    with LS.scope("alice", None, label_set="financial"):
        with pytest.raises(ApolloRefused):
            T.create(db, "alice", title="Pay the bill", parent_id=goal_id)
    db.rollback()
    db.close()
    # The lead's run writes into the goal's chat and runs under its labels,
    # held to them: it never widens.
    from src.task_scheduler import TaskScheduler
    seen = {}

    async def inner(self, task, db_, run_id=None):
        s = LS.current()
        seen.update(labels=set(s.labels), may_widen=s.may_widen, into=s.session_id,
                    cross=current_policy().cross_chat_tools, guard=current_guard().label_set,
                    new_goal_labels=LS.goal_labels())
        try:
            _read("alice", other)
        except Exception as e:  # pragma: no cover - the reader answers in a dict
            seen["read"] = str(e)
        seen["read"] = _read("alice", other)
        return "ok"
    monkeypatch.setattr(TaskScheduler, "_execute_llm_task", inner)
    ts = TaskScheduler.__new__(TaskScheduler)
    run_task = types.SimpleNamespace(id="st-1", owner="alice", session_id=goal_chat)
    assert asyncio.run(ts._execute_llm_task_held(run_task, None, run_id="r1")) == "ok"
    assert seen["labels"] == {"health"} and seen["may_widen"] is False
    assert seen["into"] == goal_chat and seen["cross"] is False and seen["guard"] == "health"
    assert seen["new_goal_labels"] == "health"
    assert "error" in seen["read"] and "only what its own labels cover" in seen["read"]["error"]
    assert world.chat_row(goal_chat) == ("health", True)    # not raised
    # A plain run is untouched.
    plain = types.SimpleNamespace(id="st-2", owner="alice", session_id=None)
    seen.clear()

    async def inner_plain(self, task, db_, run_id=None):
        seen["scope"] = LS.current()
        return "plain"
    monkeypatch.setattr(TaskScheduler, "_execute_llm_task", inner_plain)
    assert asyncio.run(ts._execute_llm_task_held(plain, None)) == "plain" and seen["scope"] is None


def test_apollo_cloud_read_needs_disclosure(world, monkeypatch):
    from src.apollo import label_scope as LS
    from src.route_locality import DisclosureRequired, RouteRefused, check_route
    monkeypatch.setattr("src.route_locality.locality",
                        lambda url: "cloud" if "openai" in str(url) else "local")
    sid = world.labeled("c5", ["health"])
    home = world.apollo_chat()
    with LS.scope("alice", home):
        check_route("https://api.openai.com/v1/chat/completions")    # nothing read yet
        _read("alice", sid)
        with pytest.raises(DisclosureRequired) as notice:
            check_route("https://api.openai.com/v1/chat/completions")
        assert notice.value.notice["session_id"] == home
        check_route("http://localhost:1234/v1")                      # local still goes
    # A local-only label refuses the cloud outright.
    world.set_label("financial", cloud_policy="local_only")
    fin = world.labeled("c5f", ["financial"])
    with LS.scope("alice", None):
        _read("alice", fin)
        with pytest.raises(RouteRefused) as refused:
            check_route("https://api.openai.com/v1/chat/completions")
        assert not isinstance(refused.value, DisclosureRequired)


def test_apollo_access_audited(world):
    from src.apollo import label_scope as LS
    from src.apollo import tasks as T
    from src.apollo.tool import _do
    sid = world.labeled("c6", ["health"])
    home = world.apollo_chat()
    db = world.db()
    goal = T.create(db, "alice", title="Recheck", brief=SECRET, labels=["legal"])
    db.commit()
    gid = goal.id
    db.close()
    with LS.scope("alice", home, run="turn-1"):
        _read("alice", sid)
        db = world.db()
        _do(db, "alice", {"action": "update_task", "id": gid, "next_step": "call them"})
        db.commit()
        db.close()
    rows = _audit()
    assert SECRET not in json.dumps(rows) and "call them" not in json.dumps(rows)
    reads = [r for r in rows if r["action"] == "apollo_read"]
    assert {(r["session_id"], r["detail"].get("into"), r["detail"].get("run")) for r in reads} >= {
        (sid, home, "turn-1")}
    assert any(r["detail"].get("opened_goal") == gid for r in reads)
    writes = [r for r in rows if r["action"] == "apollo_write"]
    assert sorted(sorted(r["detail"]["raised"]) for r in writes) == [["health"], ["legal"]]
    assert world.chat_row(home)[0] == "health+legal"
    # The goal's own chat was made labeled, and that is on the record too.
    made = [r for r in rows if r["action"] == "create" and r["detail"].get("made") == "goal_chat"]
    assert [r["labels"] for r in made] == [["legal"]]


def test_apollo_cannot_open_other_users_labeled_chats(world):
    from src.apollo import label_scope as LS
    from src.apollo import tasks as T
    from src.apollo.errors import ApolloRefused
    from src.apollo.tool import _do
    bobs = world.labeled("b1", ["health"], owner="bob")
    db = world.db()
    bob_goal = T.create(db, "bob", title="Bob's recheck", brief=SECRET, labels=["health"])
    db.commit()
    bgid = bob_goal.id
    db.close()
    home = world.apollo_chat()
    with LS.scope("alice", home) as run:
        page = _read("alice", bobs)
        assert "error" in page and SECRET not in json.dumps(page)
        db = world.db()
        with pytest.raises(ApolloRefused) as no:
            _do(db, "alice", {"action": "update_task", "id": bgid, "next_step": "x"})
        assert no.value.status == 404
        with pytest.raises(LS.LabelReachRefused) as no2:
            LS.open_goal(db, T.get(db, "bob", bgid))
        assert no2.value.status == 404
        db.close()
        assert run.labels == set()
    assert world.chat_row(home) == ("", False) or world.chat_row(home)[0] in (None, "")


def test_apollo_missing_strict_key_refused(world, monkeypatch):
    from src.apollo import label_scope as LS
    sid = world.labeled("c8", ["health"])
    home = world.apollo_chat()
    import src.label_key_health as kh
    monkeypatch.setattr(kh, "locked_sentence",
                        lambda db, ls: "Trade Secret is locked until its key is back." if ls else None)
    with LS.scope("alice", home) as run:
        page = _read("alice", sid)
        assert page["error"] == "Trade Secret is locked until its key is back."
        assert run.labels == set() and not run.widened
    assert world.chat_row(home)[0] in (None, "")
    refused = [r for r in _audit() if r["action"] == "apollo_read"]
    assert refused and refused[-1]["detail"].get("why") == "key_missing"


def test_apollo_cache_keeps_labeled_apart():
    from src.apollo import label_scope as LS
    from src.prompt_cache import openai_cache_key
    plain = openai_cache_key("s1")
    assert plain == openai_cache_key("s1")
    with LS.scope("alice", "s1", label_set="health"):
        health = openai_cache_key("s1")
    with LS.scope("alice", "s1", label_set="health+legal"):
        both = openai_cache_key("s1")
    with LS.scope("alice", "s1"):
        unlabeled_run = openai_cache_key("s1")
    assert len({plain, health, both}) == 3 and unlabeled_run == plain


def test_apollos_frame_names_a_labeled_goal_but_not_its_words(world):
    from src.apollo import tasks as T
    from src.apollo.frame import frame_messages
    home = world.apollo_chat()
    db = world.db()
    goal = T.create(db, "alice", title="Recheck", brief=SECRET, labels=["health"])
    T.set_state(goal, "needs_you", question="Is 150 over 95 still the reading?")
    db.commit()
    frame = json.dumps(frame_messages(db, "alice", home))
    db.close()
    assert "Recheck" in frame and "labeled Health" in frame
    assert "150 over 95" not in frame   # the goal's ids are random and may hold "150"
    # Once the chat holds Health, the goal's question is in its frame.
    from src.chat_labels import change_labels
    db = world.db()
    change_labels(db, home, owner="alice", add=["health"], set_by="user")
    db.close()
    db = world.db()
    assert "Is 150 over 95" in json.dumps(frame_messages(db, "alice", home))
    db.close()


def test_apollos_pane_badges_a_labeled_goal_js():
    """The pane draws a goal's labels the way the sidebar draws a chat's
    (`apolloPaneModel.goalLabels` into `chatLabels.labelBadges`)."""
    import shutil
    import subprocess
    from pathlib import Path
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    root = Path(__file__).resolve().parents[1]
    model = (root / "static" / "js" / "apolloPaneModel.js").as_uri()
    script = (f"const M = await import({json.dumps(model)});\n"
              "console.log(JSON.stringify([M.goalLabels({labels: [{key: 'health', name: 'Health',"
              " color_token: '--label-health'}, {key: 'legal', name: 'Legal'}]}),"
              " M.goalLabels({labels: []}), M.goalLabels(null)]));\n")
    proc = subprocess.run(["node", "--input-type=module", "-e", script],
                          capture_output=True, text=True, timeout=30)
    assert proc.returncode == 0, proc.stderr
    got = json.loads(proc.stdout.strip().splitlines()[-1])
    assert got[0]["color_token"] == "--label-health" and [x["name"] for x in got[0]["labels"]] == [
        "Health", "Legal"]
    assert "Health · Legal" in got[0]["summary"]
    assert got[1] is None and got[2] is None
    pane = (root / "static" / "js" / "apolloPane.js").read_text(encoding="utf-8")
    assert pane.count("labelBadges({ labels: M.goalLabels(") == 2
