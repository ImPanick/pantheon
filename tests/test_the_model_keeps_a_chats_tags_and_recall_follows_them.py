# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2406`-`B2410`: the model keeps a chat's tags, and recall follows them.

Phase 2 of the chat tags and labels plan. Every few turns a tag pass on the
task model reads the chat and answers with ops (add, rename, drop) held to a
schema; an op on a tag the person set is refused and written into the chat's
tag history with the model's reason, never applied. The memories a chat
produces carry its tags and follow them when they change, and recall ranks a
memory from a chat sharing a tag ahead of one that does not ("boost") or, by
the person's choice, recalls only those ("strict"). The vector index, which
holds everyone's memories in one collection, is asked about the person's own
memories only.

Driven: the real tag module, tag pass, extractor, memory store, scorer,
context builder and vector store over a real SQLite file and the fake Chroma
the embedding-lane tests use; `static/js/chatTags.js` under node.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
import types
import uuid
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.database import ChatTagEvent
from core.database import Session as DbSession
from src import chat_tags, memory_retrieval
from src.memory import MemoryManager

ROOT = Path(__file__).resolve().parents[1]


def _stub_multipart_if_missing(monkeypatch):
    try:
        import python_multipart  # noqa: F401
        return
    except ImportError:
        pass
    stub = types.ModuleType("python_multipart")
    stub.__version__ = "0.0.20"
    monkeypatch.setitem(sys.modules, "python_multipart", stub)


def _chat(db, owner, name):
    sid = str(uuid.uuid4())
    now = cdb.utcnow_naive()
    db.add(DbSession(id=sid, owner=owner, name=name, endpoint_url="http://localhost", model="m",
                     created_at=now, updated_at=now, last_message_at=now, last_accessed=now,
                     message_count=1))
    return sid


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import routes.chat_helpers as ch
    import routes.tag_routes as tr

    _stub_multipart_if_missing(monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    for mod, name in ((cdb, "SessionLocal"), (ch, "SessionLocal"), (tr, "SessionLocal")):
        monkeypatch.setattr(mod, name, factory)
    db = factory()
    try:
        ids = {"work": _chat(db, "alice", "Q3 budget"), "trip": _chat(db, "alice", "Lisbon"),
               "nobody": _chat(db, "alice", "Nobody"), "bob": _chat(db, "bob", "bob's")}
        db.commit()
    finally:
        db.close()
    return types.SimpleNamespace(db=factory, ids=ids, ch=ch, tr=tr, tmp=tmp_path)


def _events(world, sid):
    db = world.db()
    try:
        return [(e.action, e.old_slug, e.new_slug, e.actor, e.reason)
                for e in db.query(ChatTagEvent).filter(ChatTagEvent.session_id == sid)
                .order_by(ChatTagEvent.id)]
    finally:
        db.close()


# ── the schema ──────────────────────────────────────────────────────────────

def test_the_tag_pass_answer_is_held_to_its_schema():
    ops = chat_tags.parse_model_ops(
        'Sure! {"ops": [{"op": "add", "slug": "Budget", "reason": "numbers"},'
        ' {"op": "rename", "slug": "q3", "to": "Q3 Plan"}, {"op": "drop", "slug": "misc"}]} done')
    assert ops == [
        {"op": "add", "slug": "Budget", "to": None, "reason": "numbers"},
        {"op": "rename", "slug": "q3", "to": "Q3 Plan", "reason": None},
        {"op": "drop", "slug": "misc", "to": None, "reason": None},
    ]
    assert chat_tags.parse_model_ops('{"ops": []}') == []
    for garbage in ("no json here", '{"tags": ["a"]}', '{"ops": [{"op": "delete", "slug": "a"}]}',
                    '{"ops": [{"op": "add", "slug": "!!!"}]}', '{"ops": [{"op": "rename", "slug": "a"}]}',
                    '{"ops": [{"op": "add", "slug": "a", "reason": 7}]}', '{"ops": ["add a"]}',
                    '{"ops": [{"op": "add", "slug": "a"}'):
        with pytest.raises(ValueError):
            chat_tags.parse_model_ops(garbage)


# ── the rules the pass is held to ───────────────────────────────────────────

def test_the_model_never_touches_a_tag_the_person_set(world):
    sid = world.ids["work"]
    db = world.db()
    try:
        chat_tags.add(db, "alice", sid, "Budget")
        done = chat_tags.apply_model_ops(db, "alice", sid, [
            {"op": "drop", "slug": "budget", "to": None, "reason": "seems done"},
            {"op": "rename", "slug": "budget", "to": "Money", "reason": None},
        ], model_id="qwen")
        assert [r["why"] for r in done["refused"]] == [
            "the person set this tag, so only they change it"] * 2
        assert done["applied"] == []
        assert chat_tags.slugs_for(db, "alice", sid) == ["budget"]
    finally:
        db.close()
    refused = [e for e in _events(world, sid) if e[0] == "refuse"]
    assert refused == [
        ("refuse", "budget", None, "model:qwen",
         "drop: the person set this tag, so only they change it (seems done)"),
        ("refuse", "budget", None, "model:qwen",
         "rename: the person set this tag, so only they change it"),
    ]


def test_the_model_reuses_the_persons_words_and_keeps_to_its_cap(world):
    db = world.db()
    try:
        chat_tags.add(db, "alice", world.ids["trip"], "House Move")
        done = chat_tags.apply_model_ops(db, "alice", world.ids["work"], [
            {"op": "add", "slug": "house_move", "to": None, "reason": "boxes"},
            {"op": "add", "slug": "Taxes", "to": None, "reason": None},
            {"op": "add", "slug": "Q3", "to": None, "reason": None},
            {"op": "drop", "slug": "not-here", "to": None, "reason": None},
        ], model_id="qwen", max_model_tags=2)
        tags = chat_tags.tags_for(db, "alice", [world.ids["work"]])[world.ids["work"]]
        assert [(t["slug"], t["display"], t["source"], t["pinned"]) for t in tags] == [
            ("house-move", "House Move", "model", False), ("taxes", "Taxes", "model", False)]
        assert [op["slug"] for op in done["refused"]] == ["Q3"]
        assert [op["slug"] for op in done["skipped"]] == ["not-here"]
        renamed = chat_tags.apply_model_ops(db, "alice", world.ids["work"], [
            {"op": "rename", "slug": "taxes", "to": "Tax Return", "reason": "narrower"},
            {"op": "drop", "slug": "house-move", "to": None, "reason": None}], model_id="qwen")
        assert len(renamed["applied"]) == 2
        assert chat_tags.slugs_for(db, "alice", world.ids["work"]) == ["tax-return"]
        assert chat_tags.vocabulary(db, "alice")[0]["slug"] in {"house-move", "tax-return"}
        assert chat_tags.vocabulary(db, "bob") == []
    finally:
        db.close()


def test_the_history_records_every_change_newest_first_and_only_for_its_person(world):
    sid = world.ids["work"]
    db = world.db()
    try:
        chat_tags.add(db, "alice", sid, "Budget")
        chat_tags.apply_model_ops(db, "alice", sid, [
            {"op": "add", "slug": "Forecast", "to": None, "reason": "projections"},
            {"op": "drop", "slug": "budget", "to": None, "reason": None}], model_id="qwen")
        chat_tags.set_pinned(db, "alice", sid, "forecast", True)
        rows = chat_tags.history(db, "alice", sid)
        assert [(r["action"], r["actor"]) for r in rows] == [
            ("pin", "user"), ("refuse", "model:qwen"), ("add", "model:qwen"), ("add", "user")]
        assert rows[2]["reason"] == "projections" and rows[0]["ts"].endswith("Z")
        with pytest.raises(chat_tags.TagRefused):
            chat_tags.history(db, "bob", sid)
    finally:
        db.close()


# ── when the pass runs, and the pass itself ─────────────────────────────────

def test_the_tag_pass_runs_on_the_second_turn_then_every_few(world):
    due = [n for n in range(1, 15) if world.ch.tag_pass_due(n, every=4)]
    assert due == [2, 6, 10, 14]
    assert [n for n in range(1, 6) if world.ch.tag_pass_due(n, every=1)] == [2, 3, 4, 5]


class _Msg:
    def __init__(self, role, content):
        self.role, self.content = role, content


def _sess(sid, owner="alice"):
    return types.SimpleNamespace(
        id=sid, owner=owner, endpoint_url="http://chat", model="chat-model", headers={},
        history=[_Msg("user", "Help me plan the Q3 budget"), _Msg("assistant", "Sure, revenue first."),
                 _Msg("user", [{"type": "text", "text": "and the forecast"}])])


def _wire_the_model(monkeypatch, answer, seen):
    import src.llm_core as llm_core
    import src.task_endpoint as te

    async def _llm(url, model, messages, **kw):
        seen.append({"url": url, "model": model, "messages": messages, **kw})
        return answer

    monkeypatch.setattr(llm_core, "llm_call_async", _llm)
    monkeypatch.setattr(te, "resolve_side_job_endpoint",
                        lambda url, model, headers, owner=None: ("http://task", "task-model", {}))


def test_the_tag_pass_tags_the_chat_and_its_memories(world, monkeypatch):
    sid = world.ids["work"]
    db = world.db()
    try:
        chat_tags.add(db, "alice", sid, "Finance")
    finally:
        db.close()
    seen = []
    _wire_the_model(monkeypatch, '<think>hm</think>{"ops": [{"op": "add", "slug": "Q3 Budget",'
                    ' "reason": "the chat is about it"}, {"op": "drop", "slug": "finance"}]}', seen)
    mm = MemoryManager(str(world.tmp))
    mm.save([{"id": "m1", "text": "Q3 revenue target is 2M", "owner": "alice", "session_id": sid},
             {"id": "m2", "text": "Bob's fact", "owner": "bob", "session_id": sid},
             {"id": "m3", "text": "Elsewhere", "owner": "alice", "session_id": "other"}])

    done = asyncio.run(world.ch.auto_tag_session(_sess(sid), mm, owner="alice"))

    assert [op["slug"] for op in done["applied"]] == ["Q3 Budget"]
    assert [op["slug"] for op in done["refused"]] == ["finance"]
    assert seen[0]["model"] == "task-model" and seen[0]["url"] == "http://task"
    prompt = seen[0]["messages"][1]["content"]
    assert "finance (pinned)" in prompt and "user: and the forecast" in prompt
    db = world.db()
    try:
        assert chat_tags.slugs_for(db, "alice", sid) == ["finance", "q3-budget"]
    finally:
        db.close()
    by_id = {m["id"]: m for m in mm.load_all_for_update()}
    assert by_id["m1"]["tags"] == ["finance", "q3-budget"]
    assert not by_id["m2"].get("tags") and not by_id["m3"].get("tags")


def test_a_garbled_answer_changes_nothing_and_a_nobody_chat_is_left_alone(world, monkeypatch):
    seen = []
    _wire_the_model(monkeypatch, "I think budget is a good tag", seen)
    done = asyncio.run(world.ch.auto_tag_session(_sess(world.ids["work"]), None, owner="alice"))
    assert done["applied"] == [] and "JSON" in done["rejected"]
    assert _events(world, world.ids["work"]) == []
    _wire_the_model(monkeypatch, '{"ops": [{"op": "add", "slug": "x"}]}', seen)
    assert asyncio.run(world.ch.auto_tag_session(_sess(world.ids["nobody"]), None, owner="alice")) is None
    assert asyncio.run(world.ch.auto_tag_session(_sess(world.ids["bob"]), None, owner="alice")) is None
    assert _events(world, world.ids["nobody"]) == [] and _events(world, world.ids["bob"]) == []


# ── memories carry their chat's tags ────────────────────────────────────────

def test_an_extracted_memory_carries_its_chats_id_and_tags(world, monkeypatch):
    import services.memory.memory_extractor as mx
    import src.llm_core as llm_core

    monkeypatch.setattr(mx, "_extractions_since_audit", 0)
    sid = world.ids["work"]
    db = world.db()
    try:
        chat_tags.add(db, "alice", sid, "Budget")
    finally:
        db.close()

    async def _llm(*a, **k):
        return json.dumps([{"text": "User drives a diesel van", "category": "fact", "confidence": 0.9}])

    monkeypatch.setattr(llm_core, "llm_call_async", _llm)

    class _Chat:   # what a chat is (`core.models.Session`): an id and a name, no `session_id`
        id = sid
        name = "New chat"
        owner = "alice"

        def get_context_messages(self):
            return [{"role": "user", "content": "I drive a diesel van"},
                    {"role": "assistant", "content": "Noted."}]

    mm = MemoryManager(str(world.tmp))
    asyncio.run(mx.extract_and_store(_Chat(), mm, None, "http://x", "m"))
    stored = mm.load_all_for_update()
    assert [(m["text"], m["session_id"], m["tags"]) for m in stored] == [
        ("User drives a diesel van", sid, ["budget"])]


def test_a_tag_change_from_the_sidebar_reaches_the_chats_memories(world):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.auth_helpers import require_user

    mm = MemoryManager(str(world.tmp))
    sid = world.ids["work"]
    mm.save([{"id": "m1", "text": "Q3 revenue target is 2M", "owner": "alice", "session_id": sid}])
    app = FastAPI()
    app.include_router(world.tr.setup_tag_routes(mm))
    who = {"name": "alice"}
    app.dependency_overrides[require_user] = lambda: who["name"]
    client = TestClient(app)

    assert client.post(f"/api/session/{sid}/tags", json={"tag": "Budget"}).status_code == 200
    assert mm.load_all_for_update()[0]["tags"] == ["budget"]
    assert client.patch(f"/api/session/{sid}/tags/budget", json={"tag": "Q3"}).status_code == 200
    assert mm.load_all_for_update()[0]["tags"] == ["q3"]

    hist = client.get(f"/api/session/{sid}/tags/history")
    assert hist.status_code == 200
    assert [r["action"] for r in hist.json()["history"]] == ["rename", "add"]
    who["name"] = "bob"
    assert client.get(f"/api/session/{sid}/tags/history").status_code == 404
    who["name"] = "alice"
    assert client.delete(f"/api/session/{sid}/tags/q3").status_code == 200
    assert mm.load_all_for_update()[0]["tags"] == []


# ── recall follows the tags ─────────────────────────────────────────────────

_NOW = 1_800_000_000.0


def _mem(mid, text, tags=()):
    return {"id": mid, "text": text, "category": "fact", "timestamp": _NOW - 3600, "tags": list(tags)}


def test_boost_ranks_a_memory_from_a_chat_sharing_a_tag_first_and_says_why():
    mems = [_mem("plain", "The deadline for the report is Friday"),
            _mem("tagged", "The deadline for the report is Monday", tags=["q3-budget"])]
    plain = memory_retrieval.explain("when is the report deadline", mems, k=2, now=_NOW)
    boosted = memory_retrieval.explain("when is the report deadline", mems, k=2, now=_NOW,
                                       tags=["q3-budget"])
    assert {r["memory"]["id"] for r in plain} == {"plain", "tagged"}
    assert boosted[0]["memory"]["id"] == "tagged"
    assert boosted[0]["score"] > next(r["score"] for r in plain if r["memory"]["id"] == "tagged")
    assert "from a chat tagged q3-budget, like this one" in boosted[0]["reason"]
    # It sharpens and cannot invent: a memory that matches nothing stays out.
    assert memory_retrieval.retrieve("pizza toppings", mems, k=2, now=_NOW, tags=["q3-budget"]) == []


def test_strict_recall_keeps_the_core_facts_and_scopes_the_rest_to_the_tags():
    from src.chat_processor import ChatProcessor

    rows = [
        {"id": "me", "text": "User's name is Felix.", "category": "identity", "pinned": True, "timestamp": 3},
        _mem("tagged", "The deadline for the report is Monday", tags=["q3-budget"]),
        _mem("other", "The deadline for the report is Friday", tags=["lisbon"]),
        _mem("untagged", "The deadline for the report is Sunday"),
    ]

    class _Memory:
        def load(self, owner=None):
            return [dict(r) for r in rows]

        def increment_uses(self, ids):
            pass

    proc = ChatProcessor(memory_manager=_Memory(), personal_docs_manager=types.SimpleNamespace(rag_manager=None))

    def _text(**kw):
        preface, _, _ = proc.build_context_preface(
            message="when is the report deadline", session=types.SimpleNamespace(),
            use_rag=False, use_memory=True, **kw)
        return "\n".join(m.get("content", "") for m in preface)

    strict = _text(chat_tags=["q3-budget"], tag_recall_mode="strict")
    assert "Felix" in strict and "Monday" in strict
    assert "Friday" not in strict and "Sunday" not in strict
    boost = _text(chat_tags=["q3-budget"], tag_recall_mode="boost")
    assert "Monday" in boost and "Friday" in boost
    untagged_chat = _text(chat_tags=[], tag_recall_mode="strict")
    assert "Friday" in untagged_chat and "Sunday" in untagged_chat


# ── the index is asked about the person's own memories ─────────────────────

def test_the_vector_search_is_scoped_to_the_persons_own_memories(monkeypatch):
    import src.embedding_lanes as lanes
    from src.memory_vector import MemoryVectorStore
    from tests.helpers.embedding_lanes import FakeChroma, FakeEmbedder, patch_chroma

    patch_chroma(monkeypatch, FakeChroma())
    monkeypatch.setattr(lanes, "_build_custom_client", lambda: FakeEmbedder(768, "nomic", "http://e/v1"))
    monkeypatch.setattr(lanes, "_build_fastembed_client", lambda: FakeEmbedder(384, "mini", "local://f"))
    store = MemoryVectorStore("data")
    for i in range(30):
        store.add(f"bob-{i}", f"bob report deadline {i}")
    store.add("alice-1", "alice report deadline")

    everyone = {r["memory_id"] for r in store.search("report deadline", k=8)}
    assert len(everyone) == 8
    mine = store.search("report deadline", k=8, only=["alice-1", "alice-1", "gone"])
    assert [r["memory_id"] for r in mine] == ["alice-1"]
    assert store.search("report deadline", k=8, only=[]) == []

    asked = []
    real = store.search

    def _spy(query, k=8, only=None):
        asked.append(only)
        return real(query, k=k, only=only)

    store.search = _spy
    mems = [_mem("alice-1", "alice report deadline")]
    memory_retrieval.retrieve("report deadline", mems, k=3, vector=store, now=_NOW, owner="alice")
    memory_retrieval.retrieve("report deadline", mems, k=3, vector=store, now=_NOW)
    assert asked == [["alice-1"], None]


# ── the sidebar's half, under node ──────────────────────────────────────────

_CASES = r"""
globalThis.window = { location: { origin: 'http://x' } };
const m = await import(process.argv[2]);
const out = {};
out.actors = ['user', '', 'model', 'model:qwen', 'model:'].map(m.tagActor);
const d = { budget: 'Budget', 'q3-plan': 'Q3 Plan' };
const ev = (action, old_slug, new_slug, actor, reason) => ({ action, old_slug, new_slug, actor, reason, ts: null });
out.lines = [
  ev('add', null, 'budget', 'user'),
  ev('rename', 'budget', 'q3-plan', 'model:qwen', 'narrower'),
  ev('drop', 'q3-plan', null, 'model:qwen'),
  ev('pin', 'budget', 'budget', 'user'),
  ev('unpin', 'budget', 'budget', 'user'),
  ev('refuse', 'budget', null, 'model:qwen', 'drop: the person set this tag'),
].map((e) => m.describeTagEvent(e, d));
const calls = [];
globalThis.fetch = async (url) => { calls.push(url); return { ok: true, json: async () => ({ history: [1, 2] }) }; };
out.history = await m.fetchTagHistory('a b');
globalThis.fetch = async () => ({ ok: false, status: 404, json: async () => ({ detail: 'That chat is gone.' }) });
try { await m.fetchTagHistory('x'); } catch (e) { out.err = e.message; }
out.calls = calls;
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_tag_history_reads_as_sentences(tmp_path):
    module = tmp_path / "chatTags.mjs"
    module.write_text((ROOT / "static/js/chatTags.js").read_text())
    runner = tmp_path / "run.mjs"
    runner.write_text(_CASES)
    done = subprocess.run(["node", str(runner), module.as_uri()], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["actors"] == ["You", "You", "The model", "The model (qwen)", "The model"]
    assert out["lines"] == [
        {"label": 'You added "Budget"', "note": ""},
        {"label": 'The model (qwen) renamed "Budget" to "Q3 Plan"', "note": "narrower"},
        {"label": 'The model (qwen) removed "Q3 Plan"', "note": ""},
        {"label": 'You pinned "Budget"', "note": ""},
        {"label": 'You unpinned "Budget"', "note": ""},
        {"label": 'The model (qwen) was stopped from changing "Budget"',
         "note": "drop: the person set this tag"},
    ]
    assert out["history"] == [1, 2]
    assert out["calls"] == ["http://x/api/session/a%20b/tags/history"]
    assert out["err"] == "That chat is gone."


def test_the_pass_the_history_and_the_controls_are_wired_in():
    helpers = (ROOT / "routes/chat_helpers.py").read_text()
    assert '("tags", auto_tag_session(' in helpers and "tag_pass_due(" in helpers
    assert '_preface_kwargs["chat_tags"]' in helpers
    sessions_js = (ROOT / "static/js/sessions.js").read_text()
    assert "showTagHistory(s)" in sessions_js and "fetchTagHistory(" in sessions_js
    html = (ROOT / "static/index.html").read_text()
    assert 'id="auto-tags-toggle"' in html and 'id="tag-recall-mode-select"' in html
    memory_js = (ROOT / "static/js/memory.js").read_text()
    assert "'auto_tags'" in memory_js and "'tag_recall_mode'" in memory_js
    assert "setup_tag_routes(memory_manager)" in (ROOT / "app.py").read_text()
