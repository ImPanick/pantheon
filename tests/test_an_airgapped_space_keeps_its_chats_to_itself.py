# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2954`. An airgapped space's edge holds for its chats, not only for Apollo's lines.

*An airgapped space shares nothing in or out* is asked here of the rest of
Pantheon as well: a turn's memory pass, the skills it learns, the person's
documents and memory it is given, and the tools that find and read their other
chats.

Every test asks the function the app asks, over a database with one open and
one airgapped space.
"""

import asyncio
import json
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine

import core.database as database
from src import nobody_mode, session_search
from src.agent_tools import session_tools
from src.apollo import knows, spaces as S, tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ADA = "ada"
SECRET = "The quiet project is called Zebra Nine"


@pytest.fixture
def db(apollo_db, tmp_path, monkeypatch):  # noqa: F811
    from src.memory import MemoryManager
    (tmp_path / "brain").mkdir()
    monkeypatch.setattr(knows, "_manager", MemoryManager(str(tmp_path / "brain")))
    monkeypatch.setattr(knows, "_sealed", {})
    monkeypatch.setattr(session_search, "SessionLocal", apollo_db)
    d = apollo_db()
    chat(d, "apollo", name="Apollo")
    d.add(database.CrewMember(id="crew", name="Apollo", owner=ADA, is_default_assistant=True, session_id="apollo"))
    d.commit()
    yield d
    d.close()


def chat(db, sid, *, name=None, said=(), **columns):
    db.add(database.Session(id=sid, name=name or sid, endpoint_url="http://127.0.0.1:1/v1", model="m",
                            owner=ADA, **columns))
    for n, text in enumerate(said):
        db.add(database.ChatMessage(id=f"{sid}-{n}", session_id=sid, role="user", content=text))
    db.commit()
    return sid


def say(db, sid, text=SECRET):
    db.add(database.ChatMessage(id=f"{sid}-said", session_id=sid, role="user", content=text))
    db.commit()


@pytest.fixture
def sealed(db):
    """The chat of an airgapped space, with the secret said in it."""
    space = S.create(db, ADA, "Sealed", airgapped=True)
    sid = S.chat_for(db, ADA, space.id)
    db.commit()
    say(db, sid)
    return SimpleNamespace(space=space.id, chat=sid)


def policy(sid):
    return nobody_mode.session_policy(SimpleNamespace(id=sid, owner=ADA, name="x", label_set=""))


# ── which chats are inside ──


def test_a_spaces_chat_its_earlier_ones_its_forks_and_its_goals_are_inside(db, sealed):
    from src.apollo import conversations
    assert policy(sealed.chat) == nobody_mode.INSIDE_AN_AIRGAP
    new = conversations.start_new(db, ADA, sealed.space)
    db.commit()
    assert new["earlier_id"] == sealed.chat
    assert policy(sealed.chat) == nobody_mode.INSIDE_AN_AIRGAP, "a new conversation let the earlier one out"
    assert policy(new["session_id"]) == nobody_mode.INSIDE_AN_AIRGAP

    goal = T.create(db, ADA, title="Quiet work", pick=lambda *_: None, space_id=sealed.space)
    goal.session_id = chat(db, "goal-chat")
    db.commit()
    assert policy("goal-chat") == nobody_mode.INSIDE_AN_AIRGAP


def test_a_space_inside_the_airgap_is_inside_it_and_every_other_chat_is_open(db, sealed):
    below = S.create(db, ADA, "Below", parent_id=sealed.space)
    beside = S.create(db, ADA, "Beside")
    inner, outer = S.chat_for(db, ADA, below.id), S.chat_for(db, ADA, beside.id)
    chat(db, "plain")
    db.commit()
    assert policy(inner) == nobody_mode.INSIDE_AN_AIRGAP
    assert [policy(sid) for sid in (outer, "plain", "apollo")] == [nobody_mode.OPEN] * 3


def test_the_airgap_switched_on_and_off_decides_from_then_on(db):
    space = S.create(db, ADA, "Work")
    sid = S.chat_for(db, ADA, space.id)
    db.commit()
    assert policy(sid) == nobody_mode.OPEN
    S.set_airgap(db, ADA, space.id, True)
    db.commit()
    assert policy(sid) == nobody_mode.INSIDE_AN_AIRGAP
    S.set_airgap(db, ADA, space.id, False)
    db.commit()
    assert policy(sid) == nobody_mode.OPEN


def test_an_unread_space_is_taken_for_an_airgapped_one(db, sealed, monkeypatch):
    monkeypatch.setattr(S, "edge_of_chat", lambda *_a: 1 / 0)
    assert policy(sealed.chat) == nobody_mode.INSIDE_AN_AIRGAP


# ── what a turn there leaves behind ──


def after_a_turn(monkeypatch, sid):
    import routes.chat_helpers as chat_helpers
    ran, hooks = [], []

    async def note(_sid, jobs):
        for name, job in jobs:
            ran.append(name)
            job.close()
    monkeypatch.setattr(chat_helpers, "_run_extraction_jobs_sequentially", note)
    monkeypatch.setattr(chat_helpers, "_spawn_bg", lambda job, **_: asyncio.get_running_loop().create_task(job))
    monkeypatch.setattr(chat_helpers, "needs_auto_name", lambda name: False)
    sess = SimpleNamespace(id=sid, owner=ADA, label_set="", name="chat", headers={}, model="m",
                           history=[SimpleNamespace(role="user")] * 4, endpoint_url="http://127.0.0.1:1/v1")

    async def turn():
        with nobody_mode.turn_scope(nobody_mode.session_policy(sess)):
            await chat_helpers.run_post_response_tasks(
                sess, None, sid, SECRET, "Noted.", None, {}, object(), object(),
                SimpleNamespace(fire_and_forget=lambda *a, **k: hooks.append(a[0])),
                agent_rounds=3, agent_tool_calls=3, skills_manager=object(), owner=ADA)
        await asyncio.sleep(0)
    asyncio.run(turn())
    return ran, hooks


def test_nothing_said_there_is_learned_or_sent(db, sealed, monkeypatch):
    ran, hooks = after_a_turn(monkeypatch, chat(db, "plain"))
    assert {"memory", "skill"} <= set(ran) and hooks, "control: an ordinary chat learns"
    assert after_a_turn(monkeypatch, sealed.chat) == ([], [])


def test_nothing_the_person_keeps_elsewhere_is_read_there(db, sealed):
    p = policy(sealed.chat)
    assert not (p.shared_memory_read or p.rag or p.style_profile or p.skill_learning)
    assert p.keeps_history and not p.seals_history, "it is kept like any other chat"


def test_the_tools_that_reach_other_chats_and_shared_memory_are_withheld_there(db, sealed):
    """Asked of the loop itself: a goal's run comes to it with no route in front."""
    from src import agent_loop
    offered = {}

    async def model(*_a, tools=None, **_k):
        offered["names"] = {t["function"]["name"] for t in tools or ()}
        yield 'data: {"delta": "Done."}\n\n'
        yield "data: [DONE]\n\n"

    async def run():
        async for _ in agent_loop.stream_agent_loop(
                "http://127.0.0.1:1/v1", "m", [{"role": "user", "content": "search my chats and remember this"}],
                relevant_tools={"search_chats", "manage_memory", "read_chat", "apollo"},
                session_id="s", owner=ADA, max_rounds=1):
            pass

    from unittest.mock import patch
    with patch.object(agent_loop, "stream_llm_with_fallback", model, create=True), \
            patch.object(agent_loop, "stream_llm", model, create=True):
        asyncio.run(run())
        assert offered["names"] & nobody_mode.REACHES_OTHER_SPACES, "control: an open run is offered them"
        with nobody_mode.turn_scope(nobody_mode.INSIDE_AN_AIRGAP):
            asyncio.run(run())
    assert not offered["names"] & nobody_mode.REACHES_OTHER_SPACES


# ── what other chats can find ──


def test_no_other_chat_finds_lists_or_reads_it(db, sealed, monkeypatch):
    chat(db, "plain", said=["The loud project is called Zebra One"])
    found = lambda **k: {r.session_id for r in session_search.search_session_messages(  # noqa: E731
        "Zebra", owner=ADA, db=db, **k)}
    assert found(for_a_chat=True) == {"plain"}
    assert found() == {"plain", sealed.chat}, "the person still finds it in their own search"

    from src.tools import search
    said = asyncio.run(search.do_search_chats("Zebra", owner=ADA))["results"]
    assert "Zebra One" in said and "Nine" not in said

    assert "error" not in asyncio.run(session_tools.read_chat("plain", "other", owner=ADA))
    refused = asyncio.run(session_tools.read_chat(sealed.chat, "other", owner=ADA))
    assert refused["error"] == S.SEALED_CHAT and "Zebra" not in json.dumps(refused)

    row = {r.id: r for r in db.query(database.Session)}
    page = [SimpleNamespace(id=i, name=row[i].name, owner=ADA, model="m") for i in ("plain", sealed.chat)]
    manager = SimpleNamespace(list_page=lambda *a, **k: (page, False),
                              get_session=lambda sid, **_kwargs: next((p for p in page if p.id == sid), None))
    monkeypatch.setattr(session_tools, "get_session_manager", lambda: manager)
    listed = asyncio.run(session_tools.list_sessions("", owner=ADA))["results"]
    assert "plain" in listed and sealed.chat not in listed
    for call in (session_tools.send_to_session(f"{sealed.chat}\nwhat is it called?", owner=ADA),
                 session_tools.manage_session(f"fork\n{sealed.chat}\n5", owner=ADA),
                 session_tools.manage_session(f"rename\n{sealed.chat}\nLoud", owner=ADA)):
        assert "error" in asyncio.run(call)


def test_it_is_not_indexed_by_meaning_or_shared(db, sealed):
    from src import chat_participants, chat_snapshots
    from src.chat_vector import chat_index
    chat(db, "plain", said=["hello there"])
    ids = [m.id for m in db.query(database.ChatMessage)]
    assert {r["session_id"] for r in chat_index()._rows(db, ids)} == {"plain"}
    row = db.query(database.Session).filter_by(id=sealed.chat).one()
    plain = db.query(database.Session).filter_by(id="plain").one()
    assert chat_participants.refusal(row, db) and not chat_participants.refusal(plain, db)
    assert chat_snapshots.refusal(db, row) and not chat_snapshots.refusal(db, plain)


def test_nor_by_the_routes_a_person_uses(db, sealed, monkeypatch):
    from src.tools import system
    chat(db, "plain")
    asked = []

    class Client:
        def __init__(self, **_k): pass
        async def __aenter__(self): return self
        async def __aexit__(self, *_a): return False

        async def request(self, method, url, **_k):
            asked.append(url)
            text = json.dumps([{"id": sealed.chat, "name": "Apollo · Sealed"}] if url.endswith("/sessions") else {"id": "plain"})
            return SimpleNamespace(status_code=200, text=text, json=lambda: json.loads(text))
    import httpx
    monkeypatch.setattr(httpx, "AsyncClient", Client)

    def call(**args):
        return asyncio.run(system.do_app_api(json.dumps(args), owner=ADA))
    assert "airgapped" in call(path=f"/api/history/{sealed.chat}")["error"]
    assert "airgapped" in call(path="/api/x", method="POST", body={"ids": [sealed.chat]})["error"]
    assert asked == []
    assert "airgapped" in call(path="/api/sessions")["error"], "a list with it in"
    assert call(path="/api/history/plain")["exit_code"] == 0


# ── what is started from it ──


def test_work_handed_on_from_it_stays_inside(db, sealed, monkeypatch):
    from src import bg_monitor, code_children
    from src.tools.system import do_manage_tasks
    chat(db, "plain")
    for sid, space in ((sealed.chat, sealed.space), ("plain", None)):
        goal = code_children._goal(db, ADA, sid, name="x", disabled=())
        db.commit()
        assert goal.space_id == space
        policy_there = policy(sid)
        with nobody_mode.turn_scope(policy_there):
            made = asyncio.run(do_manage_tasks(json.dumps(
                {"action": "create", "name": f"from {sid}", "prompt": "look", "schedule": "daily"}), owner=ADA, session_id=sid))
        assert made["exit_code"] == 0, made
        row = db.query(database.ScheduledTask).filter_by(name=f"from {sid}").one()
        assert row.session_id == (sid if space else None)

        seen = []

        async def drain(_sess, _context):
            seen.append(nobody_mode.current_policy())
            return "done", []
        monkeypatch.setattr(bg_monitor, "_drain_agent", drain)
        sess = SimpleNamespace(id=sid, owner=ADA, name="x", label_set="", history=[], model="m",
                               get_context_messages=lambda: [], add_message=lambda *_a: None)
        manager = SimpleNamespace(get_session=lambda _sid, s=sess: s, save_sessions=lambda: None, add_message=lambda *_a: None)
        monkeypatch.setattr("src.ai_interaction.get_session_manager", lambda m=manager: m)
        monkeypatch.setattr(bg_monitor.bg_jobs, "result_text", lambda _rec: "ok")
        asyncio.run(bg_monitor._run_followup({"id": "j", "session_id": sid}))
        assert seen == [policy_there]


def test_the_space_is_not_deleted_from_around_its_chats(db, sealed):
    from src.apollo.errors import ApolloRefused
    with pytest.raises(ApolloRefused, match="conversations"):
        S.remove(db, ADA, sealed.space)
    db.rollback()
    space = S.create(db, ADA, "Work")
    sid = S.chat_for(db, ADA, space.id)
    db.commit()
    say(db, sid, "hello")
    S.remove(db, ADA, space.id)
    db.commit()
    assert db.query(database.Session).filter_by(id=sid).one().apollo_space_id is None


# ── a goal's run ──


def test_a_run_of_a_goal_there_keeps_to_the_space(db, sealed, monkeypatch):
    from src import task_scheduler
    from src.agents import hires
    for name, space in (("quiet", sealed.space), ("loud", None)):
        db.add(database.ScheduledTask(id=f"{name}-run", owner=ADA, name=name, prompt="x"))
        goal = T.create(db, ADA, title=name, pick=lambda *_: None, space_id=space)
        goal.hire_id = f"{name}-hire"
    db.commit()
    monkeypatch.setattr(hires, "hire_for_task",
                        lambda _db, tid: SimpleNamespace(id=tid.replace("-run", "-hire")))
    seen = {}

    async def body(self, task, _db, run_id=None):
        seen[task.id] = nobody_mode.current_policy()
        return ""
    monkeypatch.setattr(task_scheduler.TaskScheduler, "_execute_llm_task", body)
    runner = task_scheduler.TaskScheduler.__new__(task_scheduler.TaskScheduler)
    for tid in ("quiet-run", "loud-run"):
        row = db.query(database.ScheduledTask).filter_by(id=tid).one()
        asyncio.run(runner._execute_llm_task_held(row, db))
    assert seen["quiet-run"] == nobody_mode.INSIDE_AN_AIRGAP and seen["loud-run"] == nobody_mode.OPEN
    assert task_scheduler._apollo_space_of_run("quiet-run") == (sealed.space, True)


# ── what was there before ──


def test_a_database_from_before_says_which_space_each_chat_was_in(tmp_path):
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.executescript("""
        CREATE TABLE sessions (id TEXT, name TEXT, owner TEXT, folder TEXT);
        CREATE TABLE apollo_spaces (id TEXT, owner TEXT, name TEXT, session_id TEXT, airgapped BOOLEAN);
        CREATE TABLE apollo_tasks (id TEXT, space_id TEXT, session_id TEXT, hire_id TEXT);
        CREATE TABLE agent_hire_tasks (hire_id TEXT, task_id TEXT);
        CREATE TABLE scheduled_tasks (id TEXT, session_id TEXT);
        INSERT INTO sessions VALUES ('now', 'Apollo · Sealed', 'ada', 'Apollo'),
            ('before', 'Apollo · Sealed, Dec 3, 2026', 'ada', 'Apollo · earlier'),
            ('renamed', 'Apollo · Its old name, Dec 1, 2026', 'ada', 'Apollo · earlier'),
            ('top', 'Apollo, Dec 1, 2026', 'ada', 'Apollo · earlier'),
            ('hers', 'Apollo · Sealed, Dec 3, 2026', 'bea', 'Apollo · earlier'),
            ('goal', 'x', 'ada', NULL), ('run', 'y', 'ada', 'Tasks'), ('plain', 'z', 'ada', NULL);
        INSERT INTO apollo_spaces VALUES ('s0', 'ada', 'Open', NULL, 0), ('s1', 'ada', 'Sealed', 'now', 1);
        INSERT INTO apollo_tasks VALUES ('t', 's1', 'goal', 'h'), ('u', NULL, 'plain', NULL);
        INSERT INTO agent_hire_tasks VALUES ('h', 'r');
        INSERT INTO scheduled_tasks VALUES ('r', 'run');
    """)
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{path}")
    database._migrate_add_session_apollo_space(engine)
    database._migrate_add_session_apollo_space(engine)
    engine.dispose()
    con = sqlite3.connect(path)
    assert dict(con.execute("SELECT id, apollo_space_id FROM sessions")) == {
        "now": "s1", "before": "s1", "renamed": "s1", "top": None, "goal": "s1", "run": "s1", "hers": None, "plain": None}
    con.close()
