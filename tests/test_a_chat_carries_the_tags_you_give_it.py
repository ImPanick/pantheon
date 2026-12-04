# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2405`: a chat carries the tags its person gives it.

Phase 1 of the chat tags and labels plan. A person tags a chat from its row's
menu; the tag is theirs (pinned, so a model's later pass leaves it alone), two
spellings of one word are one tag, a Nobody chat takes none, another person's
chat answers "gone", and a deleted chat takes its tags and their history with
it. Every tagged chat is on the sidebar's first page, carrying its tags, and
the sidebar's half (chips, the filter bar, "By tag") is driven under node.

Driven: the real module, routes and session manager over a real SQLite file;
`static/js/chatTags.js` under node with a small DOM.
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import types
import uuid
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.database import ChatMessage as DbMessage
from core.database import ChatTag, ChatTagEvent
from core.database import Session as DbSession
from src import chat_tags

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


def _chat(db, owner, name, when, **kw):
    sid = str(uuid.uuid4())
    db.add(DbSession(id=sid, owner=owner, name=name, endpoint_url="http://localhost", model="m",
                     created_at=when, updated_at=when, last_message_at=when, last_accessed=when,
                     message_count=1, **kw))
    db.add(DbMessage(id="m-" + uuid.uuid4().hex, session_id=sid, role="user", content="hi", timestamp=when))
    return sid


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import core.session_manager as smod
    import routes.session_routes as sr
    import routes.tag_routes as tr

    _stub_multipart_if_missing(monkeypatch)
    engine = create_engine(f"sqlite:///{tmp_path / 'app.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    for mod in (smod, sr, tr):
        monkeypatch.setattr(mod, "SessionLocal", factory)
    now = cdb.utcnow_naive()
    db = factory()
    ids = {}
    try:
        ids["work"] = _chat(db, "alice", "Q3 budget", now)
        ids["old"] = _chat(db, "alice", "old trip", now - timedelta(days=400))
        ids["recent"] = [_chat(db, "alice", f"recent {i}", now - timedelta(minutes=i)) for i in range(120)]
        ids["nobody"] = _chat(db, "alice", "Nobody", now)
        ids["bob"] = _chat(db, "bob", "bob's chat", now)
        db.commit()
    finally:
        db.close()
    return types.SimpleNamespace(engine=engine, db=factory, ids=ids, smod=smod, sr=sr, tr=tr,
                                 monkeypatch=monkeypatch)


# ── the tables ──────────────────────────────────────────────────────────────

def test_the_tables_come_up_twice_without_complaint_and_hold_one_tag_per_word(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'twice.db'}")
    cdb.Base.metadata.create_all(engine)
    cdb.Base.metadata.create_all(engine)
    insp = inspect(engine)
    assert {"chat_tags", "chat_tag_events"} <= set(insp.get_table_names())
    uniques = {u["name"]: u["column_names"] for u in insp.get_unique_constraints("chat_tags")}
    assert uniques.get("uq_chat_tags_session_slug") == ["session_id", "slug"]
    indexes = {i["name"]: i["column_names"] for i in insp.get_indexes("chat_tags")}
    assert indexes.get("ix_chat_tags_owner_slug") == ["owner", "slug"]
    fks = insp.get_foreign_keys("chat_tags")
    assert any(f["referred_table"] == "sessions" and f["constrained_columns"] == ["session_id"]
               and (f.get("options") or {}).get("ondelete") == "CASCADE" for f in fks)


def test_the_tables_compile_for_postgres():
    from sqlalchemy import create_mock_engine
    from sqlalchemy.schema import CreateIndex, CreateTable

    statements = []
    engine = create_mock_engine("postgresql://", lambda sql, *a, **k: statements.append(sql))
    for table in (ChatTag.__table__, ChatTagEvent.__table__):
        statements.append(CreateTable(table))
        statements.extend(CreateIndex(ix) for ix in table.indexes)
    text = "\n".join(str(s.compile(dialect=engine.dialect)) for s in statements)
    assert "CREATE TABLE chat_tags" in text and "CREATE TABLE chat_tag_events" in text
    assert "ON DELETE CASCADE" in text
    assert "uq_chat_tags_session_slug" in text and "ix_chat_tags_owner_slug" in text
    assert "SERIAL" in text or "GENERATED" in text or "INTEGER NOT NULL" in text


# ── the rules ───────────────────────────────────────────────────────────────

def test_a_persons_tag_is_pinned_and_written_down(world):
    db = world.db()
    try:
        tag = chat_tags.add(db, "alice", world.ids["work"], "  #Budget   Review ")
        assert tag == chat_tags.Tag("budget-review", "Budget Review", "user", True)
        events = db.query(ChatTagEvent).filter(ChatTagEvent.session_id == world.ids["work"]).all()
        assert [(e.action, e.new_slug, e.actor, e.owner) for e in events] == [
            ("add", "budget-review", "user", "alice")]
    finally:
        db.close()


def test_two_spellings_are_one_tag(world):
    db = world.db()
    try:
        chat_tags.add(db, "alice", world.ids["work"], "Budget Review")
        again = chat_tags.add(db, "alice", world.ids["work"], "budget_review")
        assert again.slug == "budget-review"
        assert len(chat_tags.tags_for(db, "alice", [world.ids["work"]])[world.ids["work"]]) == 1
        assert chat_tags.slugify("ＢＵＤＧＥＴ") == "budget"      # full-width folds too
    finally:
        db.close()


def test_another_persons_chat_is_gone_and_their_tags_are_unread(world):
    db = world.db()
    try:
        chat_tags.add(db, "bob", world.ids["bob"], "private")
        with pytest.raises(chat_tags.TagRefused) as refused:
            chat_tags.add(db, "alice", world.ids["bob"], "mine now")
        assert refused.value.status == 404
        with pytest.raises(chat_tags.TagRefused):
            chat_tags.remove(db, "alice", world.ids["bob"], "private")
        assert chat_tags.tags_for(db, "alice", [world.ids["bob"]]) == {}
        assert chat_tags.tags_for(db, "bob", [world.ids["bob"]])[world.ids["bob"]][0]["slug"] == "private"
    finally:
        db.close()


def test_a_nobody_chat_takes_no_tags(world):
    db = world.db()
    try:
        with pytest.raises(chat_tags.TagRefused) as refused:
            chat_tags.add(db, "alice", world.ids["nobody"], "anything")
        assert refused.value.status == 403
        assert db.query(ChatTag).count() == 0 and db.query(ChatTagEvent).count() == 0
    finally:
        db.close()


def test_a_model_leaves_the_persons_tag_alone_and_the_person_can_adopt_a_models(world):
    db = world.db()
    sid = world.ids["work"]
    try:
        chat_tags.add(db, "alice", sid, "taxes")
        with pytest.raises(chat_tags.TagRefused) as refused:
            chat_tags.rename(db, "alice", sid, "taxes", "finance", actor="model")
        assert refused.value.status == 403
        with pytest.raises(chat_tags.TagRefused):
            chat_tags.remove(db, "alice", sid, "taxes", actor="model")

        suggested = chat_tags.add(db, "alice", sid, "travel", actor="model", reason="talks about flights")
        assert (suggested.source, suggested.pinned) == ("model", False)
        chat_tags.rename(db, "alice", sid, "travel", "trips", actor="model")      # its own: allowed
        adopted = chat_tags.add(db, "alice", sid, "Trips")
        assert adopted.pinned is True
        actions = [e.action for e in db.query(ChatTagEvent).order_by(ChatTagEvent.id).all()]
        assert actions == ["add", "add", "rename", "pin"]
        reasons = [e.reason for e in db.query(ChatTagEvent).order_by(ChatTagEvent.id).all()]
        assert reasons[1] == "talks about flights"
    finally:
        db.close()


def test_renaming_onto_a_tag_the_chat_has_folds_them(world):
    db = world.db()
    sid = world.ids["work"]
    try:
        chat_tags.add(db, "alice", sid, "money")
        chat_tags.add(db, "alice", sid, "finance")
        kept = chat_tags.rename(db, "alice", sid, "money", "Finance")
        assert kept.slug == "finance"
        assert [t["slug"] for t in chat_tags.tags_for(db, "alice", [sid])[sid]] == ["finance"]
        unpinned = chat_tags.set_pinned(db, "alice", sid, "finance", False)
        assert unpinned.pinned is False
    finally:
        db.close()


def test_a_chat_holds_a_bounded_number_of_tags(world):
    db = world.db()
    sid = world.ids["work"]
    try:
        for i in range(chat_tags.MAX_TAGS_PER_CHAT):
            chat_tags.add(db, "alice", sid, f"t{i}")
        with pytest.raises(chat_tags.TagRefused):
            chat_tags.add(db, "alice", sid, "one too many")
        with pytest.raises(chat_tags.TagRefused):
            chat_tags.add(db, "alice", sid, "###")
        assert len(chat_tags.clean_display("x" * 200)) == chat_tags.MAX_TAG_LENGTH
    finally:
        db.close()


# ── the chat's life ─────────────────────────────────────────────────────────

def test_a_deleted_chat_takes_its_tags_and_their_history(world):
    db = world.db()
    sid = world.ids["work"]
    try:
        chat_tags.add(db, "alice", sid, "budget")
        chat_tags.add(db, "alice", world.ids["old"], "budget")
    finally:
        db.close()
    sm = world.smod.SessionManager()
    assert sm.delete_session(sid) is True
    db = world.db()
    try:
        assert db.query(ChatTag).filter(ChatTag.session_id == sid).count() == 0
        assert db.query(ChatTagEvent).filter(ChatTagEvent.session_id == sid).count() == 0
        assert db.query(ChatTag).filter(ChatTag.session_id == world.ids["old"]).count() == 1
    finally:
        db.close()


def test_the_sidebars_first_page_carries_every_tagged_chat_with_its_tags(world):
    from unittest.mock import MagicMock

    from starlette.responses import Response

    db = world.db()
    try:
        chat_tags.add(db, "alice", world.ids["old"], "Lisbon")
    finally:
        db.close()
    sm = world.smod.SessionManager()
    world.monkeypatch.setattr(world.sr, "effective_user", lambda request: "alice")
    router = world.sr.setup_session_routes(sm, {})
    endpoint = next(r.endpoint for r in router.routes
                    if getattr(r, "path", "") == "/api/sessions" and "GET" in getattr(r, "methods", set()))
    rows = endpoint(request=MagicMock(query_params={}), response=Response())
    by_id = {r["id"]: r for r in rows}
    # 400 days old and past the first 100 by recency, yet on page one.
    assert world.ids["old"] in by_id
    assert by_id[world.ids["old"]]["tags"] == [
        {"slug": "lisbon", "display": "Lisbon", "source": "user", "pinned": True}]
    assert by_id[world.ids["recent"][0]]["tags"] == []
    assert world.ids["bob"] not in by_id


def test_the_routes_say_who_is_asking(world):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    from src.auth_helpers import require_user

    app = FastAPI()
    app.include_router(world.tr.setup_tag_routes())
    who = {"name": "alice"}
    app.dependency_overrides[require_user] = lambda: who["name"]
    client = TestClient(app)
    sid = world.ids["work"]

    made = client.post(f"/api/session/{sid}/tags", json={"tag": "Q3 Plan"})
    assert made.status_code == 200, made.text
    assert made.json()["tag"]["slug"] == "q3-plan"
    renamed = client.patch(f"/api/session/{sid}/tags/q3-plan", json={"tag": "Q3 Budget", "pinned": False})
    assert renamed.json()["tags"] == [{"slug": "q3-budget", "display": "Q3 Budget",
                                       "source": "user", "pinned": False}]
    assert client.patch(f"/api/session/{sid}/tags/q3-budget", json={}).status_code == 400
    assert client.post(f"/api/session/{world.ids['nobody']}/tags", json={"tag": "x"}).status_code == 403

    who["name"] = "bob"
    assert client.delete(f"/api/session/{sid}/tags/q3-budget").status_code == 404
    who["name"] = "alice"
    gone = client.delete(f"/api/session/{sid}/tags/q3-budget")
    assert gone.status_code == 200 and gone.json()["tags"] == []
    assert client.delete(f"/api/session/{sid}/tags/q3-budget").status_code == 404


# ── the sidebar's half, under node ──────────────────────────────────────────

_DOM = r"""
class El {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {};
    this.dataset = {}; this.listeners = {}; this.className = ''; this.textContent = ''; this.title = ''; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  appendChild(c) { this.children.push(c); return c; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  click() { for (const f of this.listeners.click || []) f({ stopPropagation() {} }); }
}
globalThis.window = { location: { origin: 'http://x' } };
globalThis.document = { createElement: (t) => new El(t) };
"""

_CASES = r"""
const m = await import(process.argv[2]);
const s = (id, ...tags) => ({ id, tags: tags.map(([slug, display, pinned]) => ({ slug, display, source: pinned ? 'user' : 'model', pinned })) });
const chats = [
  s('a', ['tax', 'Tax', true], ['home', 'Home', false]),
  s('b', ['tax', 'Tax', true]),
  s('c'),
  s('d', ['home', 'Home', true], ['tax', 'Tax', true], ['zoo', 'Zoo', false]),
  { id: 'e' },
];
const out = {};
out.vocab = m.tagVocabulary(chats).map((t) => [t.slug, t.count]);
out.both = m.filterByTags(chats, ['tax', 'home']).map((c) => c.id);
out.none = m.filterByTags(chats, []).length;
const g = m.groupByTag(chats);
out.groups = g.groups.map((x) => [x.slug, x.sessions.map((c) => c.id)]);
out.untagged = g.untagged.map((c) => c.id);
const chips = m.tagChips(chats[3]);
out.chips = chips.children.map((c) => [c.className, c.textContent, c.title]);
out.chipsLabel = chips.attrs['aria-label'];
out.noChips = m.tagChips(chats[2]);
let picked = null;
const bar = m.tagFilterBar(m.tagVocabulary(chats), ['tax'], (next) => { picked = next; });
out.bar = bar.children.map((b) => [b.textContent, b.attrs['aria-pressed'] ?? null, b.className]);
bar.children[1].click();
out.afterHome = picked;
bar.children[0].click();
out.afterTax = picked;
bar.children[bar.children.length - 1].click();
out.afterClear = picked;
out.noBar = m.tagFilterBar([], [], () => {});
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_sidebar_chips_filters_and_groups_by_tag(tmp_path):
    (tmp_path / "dom.mjs").write_text(_DOM)
    module = tmp_path / "chatTags.mjs"
    module.write_text("import './dom.mjs';\n" + (ROOT / "static/js/chatTags.js").read_text())
    runner = tmp_path / "run.mjs"
    runner.write_text(_CASES)
    done = subprocess.run(["node", str(runner), module.as_uri()], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["vocab"] == [["tax", 3], ["home", 2], ["zoo", 1]]
    assert out["both"] == ["a", "d"]
    assert out["none"] == 5
    assert out["groups"] == [["home", ["a", "d"]], ["tax", ["a", "b", "d"]], ["zoo", ["d"]]]
    assert out["untagged"] == ["c", "e"]
    assert out["chips"] == [
        ["session-tag-chip is-pinned", "Home", "Home (yours)"],
        ["session-tag-chip is-pinned", "Tax", "Tax (yours)"],
        ["session-tag-chip session-tag-more", "+1", "Zoo"],
    ]
    assert out["chipsLabel"] == "Tags: Home, Tax, Zoo"
    assert out["noChips"] is None
    assert out["bar"] == [
        ["Tax", "true", "session-tag-filter-btn is-on"],
        ["Home", "false", "session-tag-filter-btn"],
        ["Zoo", "false", "session-tag-filter-btn"],
        ["Clear", None, "session-tag-filter-btn session-tag-filter-clear"],
    ]
    assert out["afterHome"] == ["tax", "home"]
    assert out["afterTax"] == []
    assert out["afterClear"] == []
    assert out["noBar"] is None


def test_the_sidebar_wires_the_tags_in():
    sessions_js = (ROOT / "static/js/sessions.js").read_text()
    assert "from './chatTags.js'" in sessions_js
    assert "buildTagSubmenu(" in sessions_js and "tagFilterBar(" in sessions_js
    assert "_appendTagGroups(" in sessions_js
    assert 'data-sort="tag"' in (ROOT / "static/index.html").read_text()
    sw = (ROOT / "static/sw.js").read_text()
    assert "'/static/js/chatTags.js'" in sw
    assert "setup_tag_routes()" in (ROOT / "app.py").read_text()
