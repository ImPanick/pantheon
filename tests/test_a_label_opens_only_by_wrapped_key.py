# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2563`. A labeled chat is shared through a key wrapped for each person.

Team collaboration plan, phase 7, third part (the owner, 2026-12-11:
*"Shared chats, shared IDE access (on select repos/projects) etc…"*; the plan:
*"Labeled chats share only through a key wrapped for each participant"*).
What holds:

* a labeled chat goes to a person by name, never a group, and they get a copy
  of its data key wrapped by their own label keys; the messages stay sealed at
  rest;
* they read the chat, and what they send is sealed, through that copy alone:
  without it, or with one made for another chat, nothing opens;
* taking them out of the chat deletes their copy, whether its owner or an
  admin does it, and so does shredding the chat or erasing their account;
* each time they open it is a row of the label audit, which holds no word of
  it;
* each person is told for themselves before a turn of theirs reaches a cloud
  provider: the owner's answer is not theirs (C13);
* a chat with people in it can't have its labels changed either way, and an
  air-gapped label is never shared;
* the chat menu tells the share dialog the chat is labeled, and the live pane
  shows the notice and its *Send to* for the person sending.

Driven: the real label sealing, session manager, routes and grants over a real
SQLite file, with real accounts.
"""
from __future__ import annotations

import base64
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.models import ChatMessage
from src import chat_participants as cp
from src import label_crypto
from tests.helpers.signed_in import as_person, signed_in

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
CLOUD = "https://api.openai.com/v1/chat/completions"
SAID = "my blood pressure is 150 over 95"


class Sessions:
    """The owner's in-memory chats, as the participant routes ask for them."""

    def __init__(self, sm):
        self.sm = sm

    def get_session(self, sid):
        return self.sm.get_session(sid)


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.session_manager as smod
    import routes.chat_participant_routes as routes
    import routes.label_routes as label_routes
    import routes.session_routes as session_routes
    from src import web_push

    path = tmp_path / "app.db"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    cdb._migrate_add_label_columns(engine)
    monkeypatch.setattr(cdb, "DATABASE_URL", f"sqlite:///{path}")
    cdb._migrate_chat_messages_fts()
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    for mod in (cdb, smod, routes, label_routes, session_routes):
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", factory)
    monkeypatch.setattr(label_crypto, "_app_key", lambda: b"test-app-key-" * 4)
    label_crypto.forget_cached_keys()
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    import core.models as models
    sm = smod.SessionManager.__new__(smod.SessionManager)
    sm.sessions = {}
    monkeypatch.setattr(models, "_SESSION_MANAGER_INSTANCE", sm)   # a chat's own add persists
    yield SimpleNamespace(db=factory, path=str(path), sm=sm, am=manager, routes=routes,
                          label_routes=label_routes)
    label_crypto.forget_cached_keys()
    engine.dispose()


def _id(w, name):
    return w.am.account_id(name)


def _labeled(w, sid="chat-1", owner="bob", labels=("health",)):
    w.sm.create_session(sid, "Doctor visit", "http://localhost", "m", owner=owner, labels=list(labels))
    w.sm.add_message(sid, ChatMessage("user", SAID))
    return sid


def _client(w, who):
    app = FastAPI()
    app.include_router(w.routes.setup_chat_participant_routes(Sessions(w.sm)))
    app.include_router(w.label_routes.setup_label_routes())
    return TestClient(as_person(app, who, auth_manager=w.am))


def _bring(w, sid, who="carol", role="viewer", owner="bob"):
    return _client(w, owner).post(f"/api/session/{sid}/participants", json={"name": who, "role": role})


def _raw(w, sql, *args):
    con = sqlite3.connect(w.path)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _fresh(w):
    """A new process's view: no cached keys, no in-memory chats."""
    label_crypto.forget_cached_keys()
    w.sm.sessions = {}


def _read(w, who, sid):
    return _client(w, who).get(f"/api/shared-chats/{sid}")


# ── a key wrapped for each person ───────────────────────────────────────────

def test_a_labeled_chat_goes_to_a_person_with_their_own_key(world):
    w = world
    sid = _labeled(w)
    res = _bring(w, sid)
    assert res.status_code == 200, res.text
    copies = _raw(w, "SELECT account_id, label_set FROM chat_participant_keys WHERE session_id = ?", sid)
    assert copies == [(_id(w, "carol"), "health")]
    # Wrapped by carol's own label key, under her permanent id.
    assert _raw(w, "SELECT label FROM label_keys WHERE owner = ?", f"id:{_id(w, 'carol')}") == [("health",)]
    # At rest the words stay sealed; carol reads them through her copy.
    (content,) = _raw(w, "SELECT content FROM chat_messages WHERE session_id = ?", sid)[0]
    assert content.startswith(label_crypto.PREFIX) and "blood" not in content
    _fresh(w)
    out = _read(w, "carol", sid)
    assert out.status_code == 200, out.text
    assert [m["text"] for m in out.json()["messages"]] == [SAID]
    assert out.json()["messages"][0]["author"] == "bob"
    assert _read(w, "dave", sid).status_code == 404


def test_a_labeled_chat_is_never_shared_with_a_group(world):
    from src import groups
    w = world
    ops = groups.create(w.am, "ada", "Ops")["id"]
    groups.add_member(w.am, "ada", ops, "bob", "member")
    sid = _labeled(w)
    res = _client(w, "bob").post(f"/api/session/{sid}/participants", json={"group": ops})
    assert res.status_code == 409 and res.json()["detail"] == cp.LABELED_BY_NAME
    assert _raw(w, "SELECT COUNT(*) FROM chat_participant_keys") == [(0,)]
    assert _raw(w, "SELECT COUNT(*) FROM grants WHERE revoked_at IS NULL") == [(0,)]


def test_only_the_copy_wrapped_for_them_opens_it(world):
    w = world
    sid = _labeled(w)
    other = _labeled(w, "chat-2")
    assert _bring(w, sid).status_code == 200
    carol = _id(w, "carol")
    db = w.db()
    try:
        _fresh(w)
        with label_crypto.reading_as(carol):
            assert label_crypto.chat_key_for(db, sid)[0] == "health"
        with label_crypto.reading_as(_id(w, "dave")):
            with pytest.raises(label_crypto.LabelKeyMissing):
                label_crypto.chat_key_for(db, sid)
    finally:
        db.close()
    # Her copy moved onto another chat does not open it: it is bound to its own.
    (wrapped,) = _raw(w, "SELECT wrapped_key FROM chat_participant_keys WHERE session_id = ?", sid)[0]
    con = sqlite3.connect(w.path)
    con.execute("INSERT INTO chat_participant_keys (session_id, account_id, label_set, wrapped_key) "
                "VALUES (?, ?, 'health', ?)", (other, carol, wrapped))
    con.commit()
    con.close()
    db = w.db()
    try:
        _fresh(w)
        with label_crypto.reading_as(carol):
            with pytest.raises(label_crypto.LabelKeyMissing):
                label_crypto.chat_key_for(db, other)
    finally:
        db.close()
    # A copy that no longer opens leaves her a sentence, not someone's words.
    blob = bytearray(base64.b64decode(wrapped))
    blob[-1] ^= 1
    con = sqlite3.connect(w.path)
    con.execute("UPDATE chat_participant_keys SET wrapped_key = ? WHERE session_id = ?",
                (base64.b64encode(bytes(blob)).decode(), sid))
    con.commit()
    con.close()
    _fresh(w)
    res = _read(w, "carol", sid)
    assert res.status_code == 423 and res.json()["detail"] == cp.KEY_GONE
    assert cp.key_refusal(sid, "carol") == cp.KEY_GONE


def test_what_they_send_is_sealed_through_their_copy(world):
    from routes.chat_helpers import add_user_message
    w = world
    sid = _labeled(w)
    assert _bring(w, sid, role="editor").status_code == 200
    carol = _id(w, "carol")
    assert cp.key_refusal(sid, "carol") is None
    sess = w.sm.get_session(sid)
    handler = SimpleNamespace(update_session_name_if_needed=lambda *a: None)
    pre = SimpleNamespace(attachment_meta=None, user_content="my pulse is 88",
                          enhanced_message="my pulse is 88", text_for_context="my pulse is 88")
    add_user_message(sess, handler, pre, author_id=carol)
    rows = _raw(w, "SELECT content, author_id FROM chat_messages WHERE session_id = ? ORDER BY timestamp", sid)
    assert rows[-1][1] == carol and rows[-1][0].startswith(label_crypto.PREFIX)
    assert "pulse" not in rows[-1][0]
    _fresh(w)
    said = [(m["author"], m["text"]) for m in _read(w, "bob", sid).json()["messages"]]
    assert said[-1] == ("carol", "my pulse is 88")
    _fresh(w)
    assert [m["author"] for m in _read(w, "carol", sid).json()["messages"]] == ["bob", "You"]
    # The guest turn asks for the copy before anything is written.
    route = (ROOT / "routes" / "chat_routes.py").read_text()
    assert "_participants.key_refusal(sess.id, user)" in route
    helpers = (ROOT / "routes" / "chat_helpers.py").read_text()
    assert "with reading_as(author_id):" in helpers


# ── taking a copy away ──────────────────────────────────────────────────────

def test_taking_them_out_deletes_their_copy(world):
    from src import access
    w = world
    sid = _labeled(w)
    share = _bring(w, sid).json()["shares"][0]
    _bring(w, sid, who="dave")
    res = _client(w, "bob").delete(f"/api/session/{sid}/participants/{share['id']}")
    assert res.status_code == 200
    assert _raw(w, "SELECT account_id FROM chat_participant_keys WHERE session_id = ?", sid) == \
        [(_id(w, "dave"),)]
    _fresh(w)
    assert _read(w, "carol", sid).status_code == 404
    # An admin ending the share from the access review takes the copy too.
    db = w.db()
    try:
        row = [g for g in access.on(db, "chat", sid, owner_id=_id(w, "bob"))][0]
        access.take_back(db, row, by="ada", as_admin=True)
        db.commit()
    finally:
        db.close()
    assert _raw(w, "SELECT COUNT(*) FROM chat_participant_keys") == [(0,)]


def test_shredding_the_chat_or_erasing_the_person_deletes_every_copy(world):
    w = world
    sid = _labeled(w)
    other = _labeled(w, "chat-2")
    _bring(w, sid)
    _bring(w, sid, who="dave")
    _bring(w, other)
    db = w.db()
    try:
        assert label_crypto.shred(db, sid) is True
        db.commit()
    finally:
        db.close()
    assert _raw(w, "SELECT session_id, account_id FROM chat_participant_keys") == [(other, _id(w, "carol"))]
    assert cp.forget_account(_id(w, "carol")) == 1
    assert _raw(w, "SELECT COUNT(*) FROM chat_participant_keys") == [(0,)]
    assert _raw(w, "SELECT COUNT(*) FROM label_keys WHERE owner = ?", f"id:{_id(w, 'carol')}") == [(0,)]
    erase = (ROOT / "routes" / "auth_routes.py").read_text()
    assert "from src.chat_participants import forget_account as forget_chat_keys" in erase


# ── the audit and the cloud notice ──────────────────────────────────────────

def test_each_time_they_open_it_is_a_label_audit_row(world):
    from src.events import label_audit_rows
    w = world
    sid = _labeled(w)
    _bring(w, sid)
    _read(w, "carol", sid)
    _read(w, "carol", sid)
    _client(w, "carol").get(f"/api/shared-chats/{sid}/watch?wait=0")
    _read(w, "bob", sid)
    rows = label_audit_rows(action="participant_open", session_id=sid)
    assert len(rows) == 2
    assert {(r["actor"], tuple(r["labels"])) for r in rows} == {("carol", ("health",))}
    assert all("blood" not in str(r) for r in rows)


def test_each_person_is_told_of_a_cloud_provider_for_themselves(world):
    from src import chat_disclosures
    w = world
    sid = _labeled(w)
    _bring(w, sid, role="editor")
    _bring(w, sid, who="dave")
    provider = "openai"
    owner = _client(w, "bob").post(f"/api/session/{sid}/disclosures", json={"url": CLOUD})
    assert owner.status_code == 200, owner.text
    provider = owner.json()["disclosure"]["provider"]
    assert chat_disclosures.acknowledged(sid, provider) is True
    assert chat_disclosures.acknowledged(sid, provider, person="bob") is True
    assert chat_disclosures.acknowledged(sid, provider, person="carol") is False
    # Someone who may only read sends nothing, so has no notice to answer.
    assert _client(w, "dave").post(f"/api/session/{sid}/disclosures",
                                   json={"url": CLOUD}).status_code == 403
    assert _client(w, "ada").post(f"/api/session/{sid}/disclosures",
                                  json={"url": CLOUD}).status_code == 404
    mine = _client(w, "carol").post(f"/api/session/{sid}/disclosures", json={"url": CLOUD})
    assert mine.status_code == 200, mine.text
    assert chat_disclosures.acknowledged(sid, provider, person="carol") is True
    assert chat_disclosures.acknowledged(sid, provider, person="dave") is False
    assert _raw(w, "SELECT account_id FROM chat_participant_disclosures") == [(_id(w, "carol"),)]
    from src.events import label_audit_rows
    acks = label_audit_rows(action="disclosure_ack", session_id=sid)
    assert sorted(r["actor"] for r in acks) == ["bob", "carol"]
    locality = (ROOT / "src" / "route_locality.py").read_text()
    assert "acknowledged(guard.session_id, provider, person=guard.owner)" in locality


# ── guards ──────────────────────────────────────────────────────────────────

def test_a_chat_with_people_in_it_keeps_its_labels(world):
    from src.chat_labels import LabelRefused, change_labels
    w = world
    sid = _labeled(w)
    _bring(w, sid)
    db = w.db()
    try:
        for kw in ({"add": ["legal"]}, {"remove": ["health"], "may_lower": True}):
            with pytest.raises(LabelRefused) as e:
                change_labels(db, sid, owner="bob", **kw)
            assert "Other people are in this chat" in str(e.value)
    finally:
        db.close()


def test_an_air_gapped_label_is_never_shared(world):
    w = world
    db = w.db()
    try:
        chat = SimpleNamespace(name="Board pack", compartment=None, label_set="confidential")
        assert cp.refusal(chat, db) == cp.AIRGAPPED
        assert cp.refusal(SimpleNamespace(name="Board pack", compartment=None, label_set="health"), db) is None
    finally:
        db.close()


def test_the_menu_and_the_live_pane_carry_it():
    sessions = (JS / "sessions.js").read_text()
    assert "shareChat({ id: s.id, name: s.name, labeled: !!labelInfo(s) })" in sessions
    shared = (JS / "sharedChats.js").read_text()
    assert "import { cloudNoticeTitle, sendToProvider } from './chatLabels.js';" in shared
    assert "err.notice = d && d.reason === 'cloud_notice' ? d.notice : null;" in shared
    assert "function _noticeCard(sid, notice, then)" in shared and "await sendToProvider(sid, notice.url);" in shared
    assert "A labeled chat goes to people by name" in shared
    assert "never on your own key" in shared
    assert ".chat-live-notice {" in (ROOT / "static" / "style.css").read_text()
