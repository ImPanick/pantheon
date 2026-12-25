# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2427`-`B2428`: an air-gapped label keeps its chats apart.

Phase 6 of the chat tags and labels plan. A chat whose labels include an
air-gapped one keeps its messages in a compartment of its own (one database
per label set), never in the main database. Raising a chat into such a label
moves it there and leaves nothing behind; an admin can air-gap any label and
its chats follow. Such a chat cannot be exported, and its turns get no tool
that reaches outside Pantheon. Label-private memory is off unless every label
of the chat switches it on, recalls only from the same labels or fewer (no
read up) and keeps what it learns under the chat's full set (no write down).
Each compartment is backed up apart from the main backup, with its wrapped
keys, and a restore check proves the backup opens and the audit chain holds.

Driven: the real modules and routes over real SQLite files.
"""
from __future__ import annotations

import json
import os
import sqlite3
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect
from sqlalchemy.pool import NullPool

from core.models import ChatMessage
from src import label_crypto
from tests.helpers.cli_loader import load_script
from tests.test_a_label_can_be_raised_kept_and_purged import (  # noqa: F401 — the fixture
    _catalog_row, _change, _client, _fresh, _raw, _set, world,
)


@pytest.fixture()
def stores(world):
    from core import label_stores as ls
    ls.forget_engines()
    yield ls
    ls.forget_engines()


def _airgap_chat(world, sid, labels=("confidential",), owner="alice",
                 text_="the merger closes friday"):
    world.sm.create_session(sid, "Plans", "http://localhost", "m", owner=owner,
                            labels=list(labels))
    world.sm.add_message(sid, ChatMessage("user", text_))
    return sid


def _compartment_rows(stores, world, label_set, sql, *args):
    path = stores.sqlite_path(stores.recorded_location(label_set, world.engine))
    con = sqlite3.connect(path)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _history(world, sid):
    _fresh(world)
    return [m.content for m in world.sm.get_session(sid).history]


# ── separate storage (`B2427`) ──────────────────────────────────────────────

def test_airgap_label_stored_in_separate_db(world, stores):
    _airgap_chat(world, "c1")
    assert _raw(world, "SELECT compartment FROM sessions WHERE id = 'c1'") == [("confidential",)]
    # Not one row of it in the main database, sealed or not.
    assert _raw(world, "SELECT count(*) FROM chat_messages") == [(0,)]
    path = stores.sqlite_path(stores.recorded_location("confidential", world.engine))
    assert path and os.path.isfile(path) and os.path.abspath(path) != os.path.abspath(world.path)
    sealed = _compartment_rows(stores, world, "confidential",
                               "SELECT sealed, content FROM chat_messages WHERE session_id = 'c1'")
    assert len(sealed) == 1 and sealed[0][0] == 1 and "merger" not in sealed[0][1]
    # Read back through the same session manager as any chat.
    assert _history(world, "c1") == ["the merger closes friday"]


def test_multi_label_chat_uses_its_own_compartment(world, stores):
    _airgap_chat(world, "c1", labels=("confidential",))
    _airgap_chat(world, "c2", labels=("confidential", "health"))
    assert _raw(world, "SELECT id, compartment FROM sessions ORDER BY id") == [
        ("c1", "confidential"), ("c2", "confidential+health")]
    one = stores.sqlite_path(stores.recorded_location("confidential", world.engine))
    two = stores.sqlite_path(stores.recorded_location("confidential+health", world.engine))
    assert one != two
    assert _compartment_rows(stores, world, "confidential", "SELECT id FROM sessions") == [("c1",)]
    assert _compartment_rows(stores, world, "confidential+health",
                             "SELECT id FROM sessions") == [("c2",)]
    assert _history(world, "c2") == ["the merger closes friday"]


def test_raise_into_airgap_moves_and_purges(world, stores):
    world.sm.create_session("c1", "Plans", "http://localhost", "m", owner="alice")
    world.sm.add_message("c1", ChatMessage("user", "the merger closes friday"))
    world.sm.add_message("c1", ChatMessage("assistant", "noted"))
    assert _raw(world, "SELECT count(*) FROM chat_messages") == [(2,)]
    _change(world, "c1", add=["confidential"])
    # Gone from the main database, search index included.
    assert _raw(world, "SELECT count(*) FROM chat_messages") == [(0,)]
    assert _raw(world, "SELECT count(*) FROM chat_messages_fts WHERE chat_messages_fts MATCH 'merger'") == [(0,)]
    assert _raw(world, "SELECT compartment FROM sessions WHERE id = 'c1'") == [("confidential",)]
    assert len(_compartment_rows(stores, world, "confidential",
                                 "SELECT id FROM chat_messages WHERE session_id = 'c1'")) == 2
    assert _history(world, "c1") == ["the merger closes friday", "noted"]
    from src.events import label_audit_rows
    moves = [r for r in label_audit_rows() if r["action"] == "compartment_move"]
    assert moves and moves[0]["detail"]["to"] == "confidential"


def test_any_label_can_be_airgapped(world, stores):
    world.sm.create_session("c1", "Doctor", "http://localhost", "m", owner="alice", labels=["legal"])
    world.sm.add_message("c1", ChatMessage("user", "the deposition is tuesday"))
    assert _raw(world, "SELECT count(*) FROM chat_messages") == [(1,)]
    c = _client(world)
    r = c.put("/api/admin/labels/legal", json={"changes": {"isolation": "airgap"}})
    assert r.status_code == 200, r.text
    assert r.json()["moved"]["chats"] == 1
    assert _raw(world, "SELECT count(*) FROM chat_messages") == [(0,)]
    assert _raw(world, "SELECT compartment FROM sessions WHERE id = 'c1'") == [("legal",)]
    assert _history(world, "c1") == ["the deposition is tuesday"]
    # Taking the air gap off brings it home.
    r = c.put("/api/admin/labels/legal", json={"changes": {"isolation": "standard"}})
    assert r.status_code == 200, r.text
    assert _raw(world, "SELECT compartment FROM sessions WHERE id = 'c1'") == [(None,)]
    assert _raw(world, "SELECT count(*) FROM chat_messages") == [(1,)]
    assert _history(world, "c1") == ["the deposition is tuesday"]
    # The panel lists the compartment with its health.
    comps = {x["id"]: x for x in c.get("/api/admin/labels").json()["compartments"]}
    assert comps["legal"]["opens"] is True and comps["legal"]["chats"] == 0


def test_label_store_schema_migrates_with_main(world, stores, tmp_path):
    # A compartment written by an older Pantheon: its tables lack columns.
    old = tmp_path / "old-compartment.db"
    con = sqlite3.connect(old)
    con.execute("CREATE TABLE sessions (id VARCHAR PRIMARY KEY, owner VARCHAR)")
    con.execute("CREATE TABLE chat_messages (id VARCHAR PRIMARY KEY, session_id VARCHAR, "
                "role VARCHAR, content TEXT)")
    con.commit()
    con.close()
    eng = create_engine(f"sqlite:///{old}", poolclass=NullPool)
    added = stores._migrate_compartment(eng)
    assert "chat_messages.sealed" in added and "sessions.label_set" in added
    have = {c["name"] for c in inspect(eng).get_columns("chat_messages")}
    for table in stores._tables():
        cols = {c["name"] for c in inspect(eng).get_columns(table.name)}
        assert {c.name for c in table.columns} <= cols, table.name
    assert "sealed" in have
    # Opening it again adds nothing.
    assert stores._migrate_compartment(eng) == []
    eng.dispose()


# ── nothing leaves (`B2427`) ────────────────────────────────────────────────

def test_airgap_export_and_share_refused(world, stores):
    from src.chat_labels import export_refusal
    from src.events import label_audit_rows
    _airgap_chat(world, "c1")
    db = world.db()
    try:
        why = export_refusal(db, "c1", "alice")
    finally:
        db.close()
    assert why and "Confidential" in why
    refused = [r for r in label_audit_rows() if r["action"] == "export"]
    assert refused and refused[0]["detail"].get("refused") is True
    # An unlabeled chat exports as it always has.
    world.sm.create_session("c2", "Lunch", "http://localhost", "m", owner="alice")
    db = world.db()
    try:
        assert export_refusal(db, "c2", "alice") is None
    finally:
        db.close()
    # The export route asks before it reads a byte.
    src = open(os.path.join(os.path.dirname(__file__), "..", "routes", "session_routes.py"),
               encoding="utf-8").read()
    i = src.index("export_refusal(_db, sid")
    assert src.index("raise HTTPException(403, refused)", i) < src.index("session_manager.get_session(sid)", i)


def test_airgap_withholds_external_tools(world, stores):
    from src import nobody_mode
    from src.chat_labels import route_guard
    _airgap_chat(world, "c1")
    world.sm.create_session("c2", "Doctor", "http://localhost", "m", owner="alice", labels=["health"])
    db = world.db()
    try:
        held = route_guard(db, "c1", "alice")
        open_ = route_guard(db, "c2", "alice")
    finally:
        db.close()
    assert held is not None and held.external_tools is False
    assert open_ is not None and open_.external_tools is True
    # The stricter of two guards keeps the chat inside.
    assert open_.stricter(held).external_tools is False
    assert held.stricter(open_).external_tools is False
    withheld = nobody_mode.withheld_external()
    assert "web_search" in withheld
    inside = nobody_mode.internal_mcp_tools()
    assert not (inside & withheld)

    class Mgr:
        _tools = {"github": [{"name": "create_issue"}], "builtin": [{"name": "inside"}]}

    from src.mcp_manager import McpManager, qualify_mcp_tool_name
    keep = {qualify_mcp_tool_name("builtin", "inside")}
    dmap, q = McpManager.blocked_unless(Mgr(), keep)
    assert dmap == {"github": {"create_issue"}}
    assert q == {qualify_mcp_tool_name("github", "create_issue")}


# ── label-private memory (`B2428`) ──────────────────────────────────────────

def test_airgap_label_memory_off_by_default(world, stores):
    from src import label_memory
    db = world.db()
    try:
        for key in ("confidential", "trade_secret"):
            row = _catalog_row(db, key)
            assert row.isolation == "airgap" and not row.label_memory
        assert label_memory.enabled_for(db, "confidential") is False
    finally:
        db.close()
    _airgap_chat(world, "c1")
    db = world.db()
    try:
        assert label_memory.remember(db, "alice", "c1", "confidential", ["alice owns the deal"]) == 0
        assert label_memory.recall(db, "alice", "confidential", "deal") == []
    finally:
        db.close()
    # Switched on, it keeps under the label's own compartment, sealed.
    _set(world, "confidential", {"label_memory": True})
    db = world.db()
    try:
        assert label_memory.remember(db, "alice", "c1", "confidential", ["alice owns the deal"]) == 1
        assert label_memory.recall(db, "alice", "confidential", "deal") == ["alice owns the deal"]
    finally:
        db.close()
    assert _raw(world, "SELECT count(*) FROM label_memories") == [(0,)]
    rows = _compartment_rows(stores, world, "confidential", "SELECT content FROM label_memories")
    assert len(rows) == 1 and "deal" not in rows[0][0]


def test_no_recall_between_unrelated_label_sets(world, stores):
    from src import label_memory
    _set(world, "health", {"label_memory": True})
    _set(world, "legal", {"label_memory": True})
    world.sm.create_session("h", "Doctor", "http://localhost", "m", owner="alice", labels=["health"])
    world.sm.create_session("l", "Lawyer", "http://localhost", "m", owner="alice", labels=["legal"])
    db = world.db()
    try:
        label_memory.remember(db, "alice", "h", "health", ["takes lisinopril daily"])
        label_memory.remember(db, "alice", "l", "legal", ["lease dispute with landlord"])
        assert label_memory.recall(db, "alice", "legal", "lisinopril") == ["lease dispute with landlord"]
        assert "takes lisinopril daily" not in label_memory.recall(db, "alice", "legal", "")
        assert label_memory.recall(db, "alice", "health", "") == ["takes lisinopril daily"]
        # Another person with the same label recalls nothing of alice's.
        assert label_memory.recall(db, "bob", "health", "") == []
        # The note the chat's model sees says where it came from.
        block = label_memory.recall_block(db, "alice", "health", "lisinopril")
        assert "same labels" in block and "lisinopril" in block
    finally:
        db.close()


def test_clearance_no_read_up_no_write_down(world, stores):
    from src import label_memory
    _set(world, "health", {"label_memory": True})
    _set(world, "legal", {"label_memory": True})
    world.sm.create_session("h", "Doctor", "http://localhost", "m", owner="alice", labels=["health"])
    world.sm.create_session("hl", "Claim", "http://localhost", "m", owner="alice",
                            labels=["health", "legal"])
    db = world.db()
    try:
        label_memory.remember(db, "alice", "h", "health", ["allergic to penicillin"])
        label_memory.remember(db, "alice", "hl", "health+legal", ["injury claim settled"])
        # Read down: the two-label chat sees the one-label line.
        both = label_memory.recall(db, "alice", "health+legal", "")
        assert set(both) == {"allergic to penicillin", "injury claim settled"}
        # No read up: the one-label chat does not see the two-label line.
        assert label_memory.recall(db, "alice", "health", "") == ["allergic to penicillin"]
        # No write down: the two-label chat's line is kept under its full set.
        assert [t for _i, _s, t, _c in label_memory._open_all(db, "alice", "health")] == [
            "allergic to penicillin"]
        assert [t for _i, _s, t, _c in label_memory._open_all(db, "alice", "health+legal")] == [
            "injury claim settled"]
        # One label without memory switches it off for the whole set.
        _set(world, "legal", {"label_memory": False})
        db.expire_all()
        assert label_memory.recall(db, "alice", "health+legal", "") == []
        assert label_memory.remember(db, "alice", "hl", "health+legal", ["more"]) == 0
    finally:
        db.close()
    # Raising the one-label chat moves what it learned up with it.
    _set(world, "legal", {"label_memory": True})
    _change(world, "h", add=["legal"])
    db = world.db()
    try:
        assert label_memory.recall(db, "alice", "health", "") == []
        assert "allergic to penicillin" in label_memory.recall(db, "alice", "health+legal", "")
    finally:
        db.close()


# ── backups (`B2427`) ───────────────────────────────────────────────────────

def test_main_backup_excludes_label_stores(world, stores, tmp_path, monkeypatch):
    import tarfile
    backup = load_script("pantheon-backup")
    root = tmp_path / "install"
    data = root / "data"
    (data / "labels").mkdir(parents=True)
    (data / "label-backups" / "confidential").mkdir(parents=True)
    (data / "projects").mkdir()
    sqlite3.connect(data / "app.db").close()
    sqlite3.connect(data / "labels" / "confidential.db").close()
    (data / "label-backups" / "confidential" / "keys.json").write_text("{}")
    (data / "projects" / "notes.txt").write_text("hello")
    monkeypatch.setattr(backup, "_REPO_ROOT", root)
    monkeypatch.setattr(backup, "_DATA_DIR", data)
    monkeypatch.setattr(backup, "_BACKUP_DIR", root / "backups")
    monkeypatch.setattr(backup, "emit", lambda *a, **k: None)
    out = root / "backups" / "snap.tar.gz"
    backup.cmd_snapshot(SimpleNamespace(out=str(out), plain=True, include_research=False,
                                        include_attachments=False, pretty=False))
    with tarfile.open(out) as tar:
        names = tar.getnames()
    assert "data/app.db" in names and "data/projects/notes.txt" in names
    assert not [n for n in names if n.startswith(("data/labels", "data/label-backups"))]
    # The agent's file tools cannot reach them either.
    from src import tool_execution
    from src.constants import DATA_DIR
    for sub in ("labels", "label-backups"):
        p = os.path.realpath(os.path.join(DATA_DIR, sub, "x.db"))
        assert tool_execution._is_install_record(p)
    assert not tool_execution._is_install_record(os.path.realpath(os.path.join(DATA_DIR, "projects", "x")))


def test_compartment_backup_restores_with_keys(world, stores, tmp_path):
    _airgap_chat(world, "c1")
    _airgap_chat(world, "c2", text_="second thing")
    out = stores.backup("confidential", world.engine, dest_root=str(tmp_path / "bk"))
    assert out["chats"] == 2 and out["data_keys"] == 2 and out["label_keys"] >= 1
    folder = out["path"]
    assert sorted(os.listdir(folder)) == ["SHA256SUMS", "compartment.db", "keys.json"]
    keys = json.load(open(os.path.join(folder, "keys.json"), encoding="utf-8"))
    # Keys travel wrapped, never in the clear.
    assert {k["session_id"] for k in keys["data_keys"]} == {"c1", "c2"}
    assert keys["audit_head"]["row_hash"]
    res = stores.restore_check("confidential", world.engine, actor="root")
    assert res["ok"] is True and res["sampled"] == 2 and res["opened"] == 2, res
    # Without the key that wraps them, the backup's keys open nothing.
    world.monkeypatch.setattr(label_crypto, "_app_key", lambda: b"another-app-key" * 4)
    label_crypto.forget_cached_keys()
    res = stores.restore_check("confidential", world.engine, actor="root")
    assert res["ok"] is False and res["opened"] == 0
    # The admin routes run the same two steps.
    world.monkeypatch.setattr(label_crypto, "_app_key", lambda: b"test-app-key-" * 4)
    label_crypto.forget_cached_keys()
    c = _client(world)
    world.monkeypatch.setattr(stores, "backup_root", lambda main_bind: str(tmp_path / "bk2"))
    r = c.post("/api/admin/labels/compartments/confidential/backup")
    assert r.status_code == 200 and r.json() == {"ok": True, "chats": 2, "data_keys": 2,
                                                 "label_keys": out["label_keys"]}
    r = c.post("/api/admin/labels/compartments/confidential/restore-check")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert c.post("/api/admin/labels/compartments/nothing/backup").status_code == 400
    # The nightly run backs up every compartment and copies the chain's head in.
    done = stores.nightly(world.engine)
    assert done["backed_up"] == ["confidential"] and done["chain_heads"] == 1


def test_restore_check_verifies_decrypt_and_audit_chain(world, stores, tmp_path):
    from src.events import label_audit_rows
    _airgap_chat(world, "c1")
    out = stores.backup("confidential", world.engine, dest_root=str(tmp_path / "bk"))
    assert stores.restore_check("confidential", world.engine)["ok"] is True
    # A changed byte in the backup fails its checksum.
    with open(os.path.join(out["path"], "compartment.db"), "ab") as f:
        f.write(b"x")
    res = stores.restore_check("confidential", world.engine)
    assert res["ok"] is False and "checksum" in res["why"]
    # A fresh backup passes; then a rewritten audit row breaks the chain.
    stores.backup("confidential", world.engine, dest_root=str(tmp_path / "bk"))
    assert stores.restore_check("confidential", world.engine)["ok"] is True
    con = sqlite3.connect(world.path)
    try:
        rid, detail = con.execute("SELECT id, detail FROM events WHERE kind = 'label_audit' "
                                  "ORDER BY id LIMIT 1").fetchone()
        d = json.loads(detail)
        d["actor"] = "someone-else"
        con.execute("UPDATE events SET detail = ? WHERE id = ?", (json.dumps(d), rid))
        con.commit()
    finally:
        con.close()
    res = stores.restore_check("confidential", world.engine)
    assert res["ok"] is False and res["chain_ok"] is False
    # Every check is in the audit, pass or fail, newest first.
    checks = [r for r in label_audit_rows() if r["action"] == "restore_check"]
    assert len(checks) == 4 and checks[0]["detail"]["ok"] is False
    assert all(r["detail"]["scope"] == "compartment" for r in checks)


def test_sweep_removes_rows_a_move_left_behind(world, stores):
    _airgap_chat(world, "c1")
    _airgap_chat(world, "c2")
    # The main database lost c2 (a delete stopped between its two commits).
    con = sqlite3.connect(world.path)
    con.execute("DELETE FROM sessions WHERE id = 'c2'")
    con.commit()
    con.close()
    assert stores.sweep_strays(world.engine) == 1
    assert _compartment_rows(stores, world, "confidential", "SELECT id FROM sessions") == [("c1",)]
    assert _history(world, "c1") == ["the merger closes friday"]


def test_compartment_panel_is_wired():
    here = os.path.dirname(__file__)
    js = open(os.path.join(here, "..", "static", "js", "labelsAdmin.js"), encoding="utf-8").read()
    assert "/api/admin/labels/compartments/" in js and "Restore check" in js
    assert "_compartments(data.compartments" in js
    app = open(os.path.join(here, "..", "app.py"), encoding="utf-8").read()
    assert "label_stores.nightly" in app and "label_stores.sweep_strays" in app


def test_a_compartment_name_never_leaves_its_folder(world, stores, tmp_path, monkeypatch):
    """`B2427`. Backup and restore check take only a label set's own name, and
    a compartment that does not open is named to the admin by kind, never by
    the exception's text (it can hold a database URL with its password)."""
    import pytest
    for bad in ("../confidential", "confidential/../../x", "Confidential", ""):
        with pytest.raises(stores.CompartmentError):
            stores.backup(bad, world.engine, dest_root=str(tmp_path / "bk"))
        with pytest.raises(stores.CompartmentError):
            stores.restore_check(bad, world.engine)
    assert not (tmp_path / "bk").exists()
    _airgap_chat(world, "c1")

    def broken(*_a, **_k):
        raise RuntimeError("postgresql://pantheon:s3cret@db/labels")
    monkeypatch.setattr(stores, "engine_for", broken)
    item = next(c for c in stores.health(world.engine) if c["id"] == "confidential")
    assert item["opens"] is False and "s3cret" not in item["problem"]
    assert "RuntimeError" in item["problem"]
