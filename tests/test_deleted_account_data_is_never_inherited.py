# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2450`. A deleted person's data is erased, and nobody inherits it.

Panick, 2026-12-09: *"users should be UUID's displayed as separate users ...
That way two people with the same display/account names arent inheriting
eachothers data... because its mapped to their UUID"*. Data was filed under
the username and deleting a person left it there, so a new account with the
same name walked into all of it.

What these hold:

* every account has a permanent UUID, kept across a rename and given to
  nobody else, and a session belongs to the UUID it was issued for;
* deleting an account erases what was filed under it, and leaves everyone
  else's alone (the hash-chained label audit is kept, as its retention says);
* a name with anything still under it can't be taken, by sign-up, by an admin
  or by a rename;
* a person can export everything of theirs in one zip, with no secrets in it.
"""
import json
import time
import uuid
import zipfile
from types import SimpleNamespace

import pytest

from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def db(monkeypatch, tmp_path):
    import core.database as cdb
    import src.constants as constants
    SessionLocal, engine, tmpfile = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    for name in ("MEMORY_FILE",):
        monkeypatch.setattr(constants, name, str(tmp_path / "memory.json"))
    monkeypatch.setattr(constants, "DEEP_RESEARCH_DIR", str(tmp_path / "deep_research"))
    monkeypatch.setattr(constants, "SKILLS_DIR", str(tmp_path / "skills"))
    import routes.personal_routes as pr
    monkeypatch.setattr(pr, "UPLOADS_DIR", str(tmp_path / "personal_uploads"))
    # Every other store beside the database is this test's own too.
    import routes.email_helpers as email_helpers
    import src.integrations as integrations
    import src.web_push as web_push
    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    monkeypatch.setattr(integrations, "DATA_FILE", str(tmp_path / "integrations.json"))
    monkeypatch.setattr(web_push, "SUBSCRIPTIONS_FILE", str(tmp_path / "push_subscriptions.json"))
    monkeypatch.setattr(email_helpers, "SCHEDULED_DB", tmp_path / "scheduled_emails.db")
    prefs = {"_users": {}}
    import routes.prefs_routes as prefs_routes
    monkeypatch.setattr(prefs_routes, "_load", lambda: prefs)
    monkeypatch.setattr(prefs_routes, "_save", lambda p: prefs.update(p))
    import src.workstation_client as wc
    monkeypatch.setattr(wc, "enabled", lambda: False)
    yield SimpleNamespace(SessionLocal=SessionLocal, prefs=prefs, tmp=tmp_path)
    engine.dispose()


@pytest.fixture
def am(monkeypatch, tmp_path):
    import core.auth as auth_mod
    monkeypatch.setattr(auth_mod, "_hash_password", lambda p: f"hash:{p}")
    monkeypatch.setattr(auth_mod, "_verify_password", lambda p, h: h == f"hash:{p}")
    manager = auth_mod.AuthManager(str(tmp_path / "auth.json"))
    assert manager.create_user("root", "password1", is_admin=True)
    return manager


def _seed(db, owner):
    from core.database import (ChatMessage, Event, Memory, Note,
                               Session as DbSession, VaultItem)
    s = db.SessionLocal()
    sid = f"chat-{owner}"
    s.add(DbSession(id=sid, name=f"{owner}'s chat", endpoint_url="http://x", model="m", owner=owner))
    s.add(ChatMessage(id=f"m-{owner}", session_id=sid, role="user", content=f"hello from {owner}"))
    s.add(Note(id=f"note-{owner}", owner=owner))
    s.add(Memory(id=f"mem-{owner}", text=f"{owner} likes tea", owner=owner))
    s.add(VaultItem(id=f"v-{owner}", account=owner, label="site", sealed="SEALED"))
    s.add(Event(kind="llm_round", owner=owner))
    s.add(Event(kind="label_audit", owner=owner))
    s.commit()
    s.close()


def _count(db, model, **where):
    s = db.SessionLocal()
    try:
        return s.query(model).filter_by(**where).count()
    finally:
        s.close()


# ── ids ─────────────────────────────────────────────────────────────────────

def test_every_account_gets_its_own_permanent_uuid(am):
    assert am.create_user("alice", "password1")
    a, r = am.account_id("alice"), am.account_id("root")
    assert str(uuid.UUID(a)) == a and a != r
    assert am.username_for_id(a) == "alice"
    assert {u["username"]: u["id"] for u in am.list_users()}["alice"] == a


def test_ids_survive_a_rename_and_a_restart(am):
    assert am.create_user("alice", "password1")
    before = am.account_id("alice")
    assert am.rename_user("alice", "alicia", "root")
    assert am.account_id("alicia") == before
    import core.auth as auth_mod
    again = auth_mod.AuthManager(am.auth_path)
    assert again.account_id("alicia") == before


def test_accounts_from_before_ids_get_one_and_keep_it(tmp_path, monkeypatch):
    import core.auth as auth_mod
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"users": {"old": {"password_hash": "hash:x", "is_admin": True}}}))
    (tmp_path / "sessions.json").write_text(json.dumps(
        {"tok": {"username": "old", "expiry": time.time() + 60}}))
    manager = auth_mod.AuthManager(str(path))
    uid = manager.account_id("old")
    assert uid and json.loads(path.read_text())["users"]["old"]["id"] == uid
    # `B2452`: filed under the token's digest, not the token.
    (key, kept), = json.loads((tmp_path / "sessions.json").read_text()).items()
    assert kept["uid"] == uid and key == auth_mod._session_key("tok")
    assert manager.validate_token("tok")


def test_the_accounts_file_from_before_ids_is_retired_not_deleted(tmp_path, monkeypatch):
    """`B2453`: the migration copies auth.json and sessions.json aside first,
    owner-only, once, and the copy goes only when an admin purges it."""
    import core.auth as auth_mod
    from src.retired_stores import list_retired, purge_retired
    path = tmp_path / "auth.json"
    before = json.dumps({"users": {"old": {"password_hash": "hash:x", "is_admin": True}}})
    path.write_text(before)
    (tmp_path / "sessions.json").write_text("{}")
    auth_mod.AuthManager(str(path))
    auth_mod.AuthManager(str(path))  # a second start retires nothing more
    copies = list_retired(str(tmp_path))
    assert [c["files"] for c in copies] == [["auth.json", "sessions.json"]]
    folder = tmp_path / "retired" / copies[0]["name"]
    assert (folder / "auth.json").read_text() == before
    assert (folder / "auth.json").stat().st_mode & 0o077 == 0
    assert "id" in json.loads(path.read_text())["users"]["old"]
    assert purge_retired(str(tmp_path), "../auth.json") is False
    assert purge_retired(str(tmp_path), copies[0]["name"]) is True
    assert list_retired(str(tmp_path)) == [] and path.exists()


def test_no_retired_copy_means_no_migration(tmp_path, monkeypatch):
    import core.auth as auth_mod
    import src.retired_stores as rs
    path = tmp_path / "auth.json"
    path.write_text(json.dumps({"users": {"old": {"password_hash": "hash:x"}}}))

    def refuse(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(rs, "retire", refuse)
    auth_mod.AuthManager(str(path))
    assert "id" not in json.loads(path.read_text())["users"]["old"]


def test_a_session_belongs_to_the_account_not_the_name(am):
    assert am.create_user("alice", "password1")
    token = am.create_session("alice", "password1")
    from core.auth import _session_key
    stale = dict(am._sessions[_session_key(token)])
    assert am.delete_user("alice", "root")
    assert am.create_user("alice", "password2")
    # A session that outlived the first alice somehow (a copied sessions.json)
    # names her id, and the new alice has another.
    am._sessions[_session_key(token)] = stale
    assert am.validate_token(token) is False
    assert am.get_username_for_token(token) is None


# ── held names ──────────────────────────────────────────────────────────────

def test_a_held_name_cant_be_taken_until_released(am):
    am.hold_name("alice", account_id=str(uuid.uuid4()), left=["uploads"])
    assert am.create_user("alice", "password1") is False
    assert am.release_name("alice")
    assert am.create_user("alice", "password1")


def test_data_left_under_a_name_with_no_account_blocks_it(db, am):
    from src.account_data import held_or_owned, name_has_data
    _seed(db, "ghost")
    assert "notes" in name_has_data("ghost")
    assert held_or_owned("ghost", am)
    assert held_or_owned("nobody-yet", am) is None


def test_a_store_that_could_not_be_read_refuses_a_name_and_holds_nothing(am, monkeypatch):
    from src import account_data
    monkeypatch.setattr(account_data, "name_has_data", lambda *a, **k: ["database (could not be checked)"])
    assert account_data.held_or_owned("fred", am)
    assert "fred" not in am.held_names


# ── erase ───────────────────────────────────────────────────────────────────

def test_erasing_a_name_takes_everything_of_theirs_and_nothing_else(db):
    from core.database import (ChatMessage, Event, Memory, Note,
                               Session as DbSession, VaultItem)
    from src.account_data import erase_owner, name_has_data
    _seed(db, "alice")
    _seed(db, "bob")
    json.dump([{"owner": "alice", "text": "a"}, {"owner": "bob", "text": "b"}],
              open(db.tmp / "memory.json", "w"))
    db.prefs["_users"].update({"alice": {"theme": "x"}, "bob": {"theme": "y"}})

    report = erase_owner(SimpleNamespace(), ["Alice"])

    assert report["left"] == []
    for model, col in ((DbSession, "owner"), (Note, "owner"), (Memory, "owner"), (VaultItem, "account")):
        assert _count(db, model, **{col: "alice"}) == 0
        assert _count(db, model, **{col: "bob"}) == 1
    assert _count(db, ChatMessage, session_id="chat-alice") == 0
    assert _count(db, ChatMessage, session_id="chat-bob") == 1
    # Shares are grants filed by account id since `B2554`; the account's
    # deletion revokes them (`src.access.forget_account`, driven in
    # `test_a_person_is_followed_onto_other_peoples_boards_and_designs.py`).
    assert _count(db, Event, owner="alice", kind="llm_round") == 0
    assert _count(db, Event, owner="alice", kind="label_audit") == 1
    assert [r["owner"] for r in json.load(open(db.tmp / "memory.json"))] == ["bob"]
    assert set(db.prefs["_users"]) == {"bob"}
    assert name_has_data("alice") == []
    assert name_has_data("bob")


def _client(am, name):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from routes.auth_routes import setup_auth_routes
    from tests.helpers.signed_in import as_person
    app = FastAPI()
    app.include_router(setup_auth_routes(am))
    as_person(app, name, auth_manager=am)
    return TestClient(app)


def test_an_admin_delete_erases_them_and_a_new_alice_starts_empty(db, am, monkeypatch):
    import core.auth
    from core.database import Note
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", am)
    _seed(db, "alice")
    assert am.create_user("alice", "password1")
    uid = am.account_id("alice")

    r = _client(am, "root").request("DELETE", "/api/auth/users", json={"username": "alice"})
    assert r.status_code == 200, r.text
    assert r.json()["left"] == [] and r.json()["erased"]
    assert _count(db, Note, owner="alice") == 0
    assert am.deleted_accounts[uid]["erased"] is True
    assert "alice" not in am.held_names

    r = _client(am, "root").post("/api/auth/users", json={"username": "alice", "password": "password2"})
    assert r.status_code == 200, r.text
    assert am.account_id("alice") != uid


def test_an_admin_cant_hand_a_ghosts_name_out_and_can_erase_it(db, am, monkeypatch):
    import core.auth
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", am)
    _seed(db, "ghost")  # an account deleted before deletion erased anything
    c = _client(am, "root")
    r = c.post("/api/auth/users", json={"username": "ghost", "password": "password2"})
    assert r.status_code == 409 and "deleted account" in r.json()["detail"]
    # Refusing the name lists it with what is there, which is where Erase is.
    assert "notes" in c.get("/api/auth/held-names").json()["held"]["ghost"]["left"]
    r = c.post("/api/auth/held-names/ghost/erase")
    assert r.status_code == 200 and r.json()["released"] is True
    r = c.post("/api/auth/users", json={"username": "ghost", "password": "password2"})
    assert r.status_code == 200, r.text


def test_a_person_can_export_then_close_their_own_account(db, am, monkeypatch):
    import core.auth
    from core.database import Note
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", am)
    _seed(db, "alice")
    assert am.create_user("alice", "password1")
    c = _client(am, "alice")
    r = c.get("/api/auth/me/export")
    assert r.status_code == 200 and r.headers["content-type"] == "application/zip"
    import io
    assert "database/notes.json" in zipfile.ZipFile(io.BytesIO(r.content)).namelist()
    assert c.post("/api/auth/me/delete", json={"password": "wrong"}).status_code == 403
    r = c.post("/api/auth/me/delete", json={"password": "password1"})
    assert r.status_code == 200, r.text
    assert "alice" not in am.users and _count(db, Note, owner="alice") == 0


# ── closing your own account ────────────────────────────────────────────────

def test_the_last_admin_cant_close_their_own_account(am):
    assert am.close_own_account("root") == "last_admin"
    assert am.create_user("alice", "password1")
    assert am.close_own_account("alice") == "ok"
    assert "alice" not in am.users


# ── export ──────────────────────────────────────────────────────────────────

def test_export_holds_their_records_and_no_secrets(db, am):
    from src.account_data import export_owner
    _seed(db, "alice")
    _seed(db, "bob")
    assert am.create_user("alice", "password1")
    result = export_owner(SimpleNamespace(), "alice", auth_manager=am)
    try:
        with zipfile.ZipFile(result["path"]) as zf:
            names = set(zf.namelist())
            account = json.loads(zf.read("account.json"))
            notes = json.loads(zf.read("database/notes.json"))
            vault = json.loads(zf.read("database/vault_items-account.json"))
            blob = b"".join(zf.read(n) for n in names)
    finally:
        import os
        os.remove(result["path"])
    assert account["id"] == am.account_id("alice")
    assert "password_hash" not in account
    assert [n["id"] for n in notes] == ["note-alice"]
    assert "sealed" not in vault[0]
    assert b"SEALED" not in blob and b"hash:password1" not in blob
    assert b"note-bob" not in blob
    assert {"manifest.json", "README.txt"} <= names


def test_an_admin_lists_and_purges_retired_copies_and_a_member_cant(am, tmp_path, monkeypatch):
    import core.auth
    from src.retired_stores import retire
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", am)
    assert am.create_user("bob", "password1")
    (tmp_path / "x.json").write_text("{}")
    name = retire(str(tmp_path), "test", [str(tmp_path / "x.json")])
    assert _client(am, "bob").get("/api/auth/retired").status_code == 403
    assert _client(am, "bob").delete(f"/api/auth/retired/{name}").status_code == 403
    listed = _client(am, "root").get("/api/auth/retired").json()["retired"]
    assert name in [c["name"] for c in listed]
    assert _client(am, "root").delete(f"/api/auth/retired/{name}").status_code == 200
    assert _client(am, "root").delete(f"/api/auth/retired/{name}").status_code == 404
