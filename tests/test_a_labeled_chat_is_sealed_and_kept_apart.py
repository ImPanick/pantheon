# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2411`-`B2415`: a labeled chat is sealed and kept apart.

Phase 3 of the chat tags and labels plan. A person starts a chat with one or
more sensitivity labels (Health, Legal, Financial; Confidential and Trade
Secret wait for their separate storage). The strictest setting of each control
wins; the chat's messages are ciphertext at rest under a key wrapped by every
one of its labels' keys, bound to the chat and its label set; it never reaches
the search index, the vectors, memory, skills, webhooks or another chat's
tools; and every opening, deletion and admin act on it is in a hash-chained
audit that holds no word of it and keeps its own retention.

Driven: the real modules, routes and session manager over a real SQLite file
(FTS5 included); `static/js/chatLabels.js` under node with a small DOM.
"""
from __future__ import annotations

import json
import shutil
import sqlite3
import subprocess
import sys
import types
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.models import ChatMessage
from src import label_crypto, label_policy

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


@pytest.fixture()
def world(monkeypatch, tmp_path):
    import core.session_manager as smod
    import routes.label_routes as lr
    import src.chat_vector as cv
    import src.session_search as ss

    _stub_multipart_if_missing(monkeypatch)
    path = tmp_path / "app.db"
    engine = create_engine(f"sqlite:///{path}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    cdb._migrate_add_label_columns(engine)
    monkeypatch.setattr(cdb, "DATABASE_URL", f"sqlite:///{path}")
    cdb._migrate_chat_messages_fts()
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    for mod in (smod, lr, cv, ss):
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", factory)
    monkeypatch.setattr(label_crypto, "_app_key", lambda: b"test-app-key-" * 4)
    label_crypto.forget_cached_keys()
    sm = smod.SessionManager.__new__(smod.SessionManager)
    sm.sessions = {}
    yield types.SimpleNamespace(engine=engine, db=factory, path=str(path), sm=sm, smod=smod,
                                monkeypatch=monkeypatch, tmp=tmp_path)
    label_crypto.forget_cached_keys()


def _labeled(world, sid, labels, owner="alice", text_="my blood pressure is 150 over 95"):
    world.sm.create_session(sid, "Doctor visit", "http://localhost", "m", owner=owner, labels=labels)
    world.sm.add_message(sid, ChatMessage("user", text_, metadata={"note": "kept quiet"}))
    return sid


def _plain(world, sid, owner="alice", text_="the walrus migrates in spring"):
    world.sm.create_session(sid, "Walrus facts", "http://localhost", "m", owner=owner)
    world.sm.add_message(sid, ChatMessage("user", text_))
    return sid


def _raw(world, sql, *args):
    con = sqlite3.connect(world.path)
    try:
        return con.execute(sql, args).fetchall()
    finally:
        con.close()


def _fresh(world):
    """A new process's view: no cached keys, no memo, no in-memory chats."""
    label_crypto.forget_cached_keys()
    world.sm.sessions = {}


# ── the combined policy (decision 12) ───────────────────────────────────────

def _row(key, **kw):
    base = dict(key=key, name=key.title(), level=1, color_token=f"--label-{key}",
                cloud_policy="allow", key_mode="simple", kek_ref=None, isolation="standard",
                store_ref=None, label_memory=True, export_allowed=True, retention_days=None,
                hold_min_days=None, audit_retention_days=2190, enabled=True)
    base.update(kw)
    return types.SimpleNamespace(**base)


def test_effective_policy_strictest_wins():
    pol = label_policy.effective_policy
    # cloud: local_only beats baa_only beats allow
    assert pol([_row("a"), _row("b", cloud_policy="baa_only")]).cloud_policy == "baa_only"
    assert pol([_row("a", cloud_policy="local_only"), _row("b", cloud_policy="baa_only")]).cloud_policy == "local_only"
    # key mode: strict if any is
    assert pol([_row("a"), _row("b", key_mode="strict")]).key_mode == "strict"
    # storage: air-gapped if any is, and an air gap withholds export and external tools
    gap = pol([_row("a"), _row("b", isolation="airgap")])
    assert gap.isolation == "airgap" and gap.export_allowed is False and gap.external_tools is False
    # export: only if every label allows it
    assert pol([_row("a"), _row("b", export_allowed=False)]).export_allowed is False
    assert pol([_row("a"), _row("b")]).export_allowed is True
    # label memory: only if every label has it on
    assert pol([_row("a"), _row("b", label_memory=False)]).label_memory is False
    # purge: the shortest; hold: the longest; audit: the longest
    p = pol([_row("a", retention_days=30, hold_min_days=10, audit_retention_days=365),
             _row("b", retention_days=90, hold_min_days=60, audit_retention_days=3000)])
    assert (p.retention_days, p.hold_min_days, p.audit_retention_days) == (30, 60, 3000)
    assert p.retention_conflict is True   # the purge comes before the hold; the hold wins
    assert pol([_row("a", retention_days=None), _row("b", retention_days=None)]).retention_days is None
    # colour: the highest level's
    assert pol([_row("a", level=1), _row("b", level=3)]).color_token == "--label-b"
    # the sentence
    assert pol([_row("a", cloud_policy="local_only", export_allowed=False)]).summary() == \
        "local models only, kept apart from shared memory, no export"


def test_every_label_offers_every_control(world):
    db = world.db()
    try:
        rows = label_policy.catalog(db)
        assert {r.key for r in rows} == {"health", "legal", "financial", "confidential", "trade_secret"}
        for r in rows:
            for c in label_policy.CONTROLS:
                assert hasattr(r, c), (r.key, c)
        by = {r.key: r for r in rows}
        # Trade Secret waits for its own key; the other four are on, Confidential
        # in its compartment (`B2427`).
        assert [k for k in ("health", "legal", "financial", "confidential") if by[k].enabled] == \
            ["health", "legal", "financial", "confidential"]
        assert not by["trade_secret"].enabled
        # Any control on any label, Health as much as the rest.
        changes = {"name": "Health", "level": 3, "color_token": "--label-legal",
                   "cloud_policy": "local_only", "label_memory": True, "export_allowed": False,
                   "retention_days": 400, "hold_min_days": 30, "audit_retention_days": 3000}
        changed = label_policy.apply_changes(by["health"], changes)
        assert set(changed) == set(changes) - {"name"}
        with pytest.raises(label_policy.LabelRefused):
            label_policy.apply_changes(by["health"], {"cloud_policy": "sometimes"})
        with pytest.raises(label_policy.LabelRefused):
            label_policy.apply_changes(by["health"], {"enabled": "yes"})
        # Any label can be air-gapped and stay on (`B2427`); a strict key
        # without its key cannot be on.
        assert label_policy.apply_changes(by["legal"], {"isolation": "airgap", "enabled": True})
        assert by["legal"].isolation == "airgap" and by["legal"].enabled
        with pytest.raises(label_policy.LabelRefused):
            label_policy.apply_changes(by["financial"], {"key_mode": "strict", "kek_ref": "env:PANTHEON_NO_SUCH_KEY"})
    finally:
        db.rollback()
        db.close()


def test_strict_key_turns_on_only_with_its_key_outside_the_data(world, monkeypatch, tmp_path):
    db = world.db()
    try:
        row = {r.key: r for r in label_policy.catalog(db)}["legal"]
        monkeypatch.setenv("PANTHEON_TEST_LEGAL_KEK", "x" * 32)
        # `B2424`: on, it waits for the recovery copy; off, it takes the key.
        with pytest.raises(label_policy.LabelRefused):
            label_policy.apply_changes(row, {"key_mode": "strict", "kek_ref": "env:PANTHEON_TEST_LEGAL_KEK"})
        label_policy.apply_changes(row, {"enabled": False, "key_mode": "strict",
                                         "kek_ref": "env:PANTHEON_TEST_LEGAL_KEK"})
        fp = label_crypto.strict_kek_status("env:PANTHEON_TEST_LEGAL_KEK")["fingerprint"]
        label_policy.confirm_recovery(row, fp)
        label_policy.apply_changes(row, {"enabled": True})
        assert row.enabled and row.kek_fingerprint == fp
        monkeypatch.delenv("PANTHEON_TEST_LEGAL_KEK")
        assert label_policy.enable_blocker(row)
        assert label_crypto.strict_kek_status("env:PANTHEON_TEST_LEGAL_KEK")["present"] is False
    finally:
        db.rollback()
        db.close()


# ── sealing ─────────────────────────────────────────────────────────────────

def test_labeled_messages_ciphertext_at_rest(world):
    sid = _labeled(world, "c1", ["health", "financial"])
    raw = _raw(world, "SELECT content, metadata, sealed FROM chat_messages WHERE session_id = ?", sid)
    assert raw and all(r[2] == 1 for r in raw)
    blob = json.dumps(raw)
    assert "blood pressure" not in blob and "kept quiet" not in blob
    assert all(str(r[0]).startswith(label_crypto.PREFIX) for r in raw)
    _fresh(world)
    sess = world.sm.get_session(sid)
    assert [m.content for m in sess.history] == ["my blood pressure is 150 over 95"]
    assert sess.label_set == "financial+health"
    raw_sess = _raw(world, "SELECT label_set, sealed FROM sessions WHERE id = ?", sid)
    assert raw_sess == [("financial+health", 1)]


def test_multi_label_chat_needs_every_key(world):
    sid = _labeled(world, "c2", ["health", "financial"])
    with world.engine.begin() as conn:
        conn.execute(text("DELETE FROM label_keys WHERE label = 'financial'"))
    _fresh(world)
    db = world.db()
    try:
        with pytest.raises(label_crypto.LabelKeyMissing):
            label_crypto.chat_key_for(db, sid)
        row = db.query(cdb.ChatMessage).filter(cdb.ChatMessage.session_id == sid).first()
        assert row.content == label_crypto.SEALED_PLACEHOLDER
    finally:
        db.close()


def test_aad_binds_label_set(world):
    a = _labeled(world, "ca", ["health"], text_="alpha secret")
    _labeled(world, "cb", ["health"], text_="bravo words")
    blob = _raw(world, "SELECT content FROM chat_messages WHERE session_id = ?", a)[0][0]
    # Ciphertext moved into another chat does not open there.
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE chat_messages SET content = :c WHERE session_id = 'cb'"), {"c": blob})
    _fresh(world)
    db = world.db()
    try:
        row = db.query(cdb.ChatMessage).filter(cdb.ChatMessage.session_id == "cb").first()
        assert row.content == label_crypto.SEALED_PLACEHOLDER
    finally:
        db.close()
    # A chat's label set rewritten under it does not open either.
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE sessions SET label_set = 'financial+health' WHERE id = :i"), {"i": a})
    _fresh(world)
    db = world.db()
    try:
        row = db.query(cdb.ChatMessage).filter(cdb.ChatMessage.session_id == a).first()
        assert row.content == label_crypto.SEALED_PLACEHOLDER
    finally:
        db.close()


def test_other_user_cannot_open_labeled_chat(world):
    sid = _labeled(world, "c3", ["health"])
    _labeled(world, "c4", ["health"], owner="bob", text_="bob's own")
    with world.engine.begin() as conn:   # the chat handed to bob's name under it
        conn.execute(text("UPDATE sessions SET owner = 'bob' WHERE id = :i"), {"i": sid})
    _fresh(world)
    db = world.db()
    try:
        with pytest.raises(label_crypto.LabelKeyMissing):
            label_crypto.chat_key_for(db, sid)
        row = db.query(cdb.ChatMessage).filter(cdb.ChatMessage.session_id == sid).first()
        assert row.content == label_crypto.SEALED_PLACEHOLDER
    finally:
        db.close()
    keys = _raw(world, "SELECT owner, label FROM label_keys ORDER BY owner")
    assert keys == [("alice", "health"), ("bob", "health")]


def test_kek_rotation_rewraps(world):
    sid = _labeled(world, "c5", ["health", "legal"])
    before = _raw(world, "SELECT kek_id, wrapped_key FROM label_keys ORDER BY label")
    db = world.db()
    try:
        done = label_crypto.rewrap_all(db)
    finally:
        db.close()
    after = _raw(world, "SELECT kek_id, wrapped_key FROM label_keys ORDER BY label")
    assert done["rewrapped"] == 2 and done["generation"] == 2
    assert all(k == "simple:g2" for k, _ in after)
    assert [w for _, w in before] != [w for _, w in after]
    _fresh(world)
    assert [m.content for m in world.sm.get_session(sid).history] == ["my blood pressure is 150 over 95"]


# ── kept apart ──────────────────────────────────────────────────────────────

def test_no_memory_or_skill_on_labeled_chat(world):
    from src.nobody_mode import KEPT_APART, OPEN, session_policy
    sid = _labeled(world, "c6", ["legal"])
    _plain(world, "p1")
    _fresh(world)
    pol = session_policy(world.sm.get_session(sid))
    assert pol == KEPT_APART
    assert not (pol.shared_memory_read or pol.shared_memory_write or pol.skill_learning or pol.rag
                or pol.style_profile or pol.webhooks or pol.gallery or pol.library
                or pol.cross_chat_tools or pol.log_user_text)
    assert pol.keeps_history and pol.seals_history
    assert session_policy(world.sm.get_session("p1")) == OPEN
    # A chat whose labels cannot be read is taken as labeled, never as open.
    stub = types.SimpleNamespace(id="c6", label_set=None)
    assert session_policy(stub) == KEPT_APART


def test_labeled_chat_absent_from_fts_and_vectors(world):
    sid = _labeled(world, "c7", ["health"], text_="walrus symptoms")
    _plain(world, "p2", text_="walrus migration")
    fts = _raw(world, "SELECT session_id FROM chat_messages_fts WHERE chat_messages_fts MATCH 'walrus'")
    assert fts == [("p2",)]
    # An edit to a sealed row does not put it in the index either.
    db = world.db()
    try:
        row = db.query(cdb.ChatMessage).filter(cdb.ChatMessage.session_id == sid).first()
        row.content = "walrus again"
        db.commit()
    finally:
        db.close()
    assert _raw(world, "SELECT session_id FROM chat_messages_fts WHERE chat_messages_fts MATCH 'walrus'") == [("p2",)]
    from src.chat_vector import ChatVectorIndex
    ids = [r[0] for r in _raw(world, "SELECT id FROM chat_messages")]
    db = world.db()
    try:
        rows = ChatVectorIndex._rows(None, db, ids)
    finally:
        db.close()
    assert {r["session_id"] for r in rows} == {"p2"}


def test_search_and_read_chat_tools_skip_labeled(world, monkeypatch):
    import asyncio

    from src.agent_tools import session_tools
    from src.session_search import search_session_messages, search_session_titles
    sid = _labeled(world, "c8", ["health"], text_="walrus symptoms")
    _plain(world, "p3", text_="walrus migration")
    hits = search_session_messages("walrus", owner="alice", restrict_owner=True, include_legacy_owner=False)
    assert {h.session_id for h in hits} == {"p3"}
    # Found by its own title, which is not sealed, and with its labels to show.
    titles = search_session_titles("doctor", owner="alice", restrict_owner=True, include_legacy_owner=False)
    assert [(t["session_id"], [lab["name"] for lab in t["labels"]["labels"]]) for t in titles] == [(sid, ["Health"])]
    page = session_tools._read_chat_page("alice", sid, 1)
    assert page["error"] == session_tools.LABELED_CHAT
    monkeypatch.setattr(session_tools, "get_session_manager", lambda: world.sm)
    out = asyncio.run(session_tools.send_to_session(f"{sid}\nhi", session_id="p3", owner="alice"))
    assert "error" in out and "label" in json.dumps(out).lower()


def test_sealed_tags_store_no_word(world):
    from src import chat_tags
    sid = _labeled(world, "c9", ["health"])
    db = world.db()
    try:
        chat_tags.add(db, "alice", sid, "Cardiology")
        db.commit()
        tags = chat_tags.tags_for(db, "alice", [sid])[sid]
    finally:
        db.close()
    assert [t["display"] for t in tags] == ["Cardiology"]
    raw = json.dumps(_raw(world, "SELECT * FROM chat_tags") + _raw(world, "SELECT * FROM chat_tag_events"))
    assert "ardiology" not in raw


# ── the audit ───────────────────────────────────────────────────────────────

def test_audit_chain_detects_tamper(world):
    from src.events import record_label_audit, verify_label_audit
    _labeled(world, "c10", ["health"])
    assert record_label_audit("open", owner="alice", session_id="c10", labels=["health"], actor="alice")
    ok = verify_label_audit()
    assert ok["ok"] and ok["checked"] >= 2
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE events SET owner = 'mallory' WHERE kind = 'label_audit' "
                          "AND id = (SELECT MIN(id) FROM events WHERE kind = 'label_audit')"))
    bad = verify_label_audit()
    assert bad["ok"] is False and bad["broken_at"] is not None
    # A row removed from the middle breaks it too. (The oldest row going is
    # a prune: the oldest row left starts the chain.)
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE events SET owner = 'alice' WHERE kind = 'label_audit'"))
    record_label_audit("open", owner="alice", session_id="c10", labels=["health"], actor="alice")
    record_label_audit("open", owner="alice", session_id="c10", labels=["health"], actor="alice")
    assert verify_label_audit() == {"ok": True, "checked": 4, "broken_at": None, "why": None}
    with world.engine.begin() as conn:
        conn.execute(text("DELETE FROM events WHERE kind = 'label_audit' AND id = "
                          "(SELECT MIN(id) FROM events WHERE kind = 'label_audit')"))
    assert verify_label_audit()["ok"] is True
    with world.engine.begin() as conn:
        conn.execute(text("DELETE FROM events WHERE kind = 'label_audit' AND id = "
                          "(SELECT id FROM events WHERE kind = 'label_audit' ORDER BY id LIMIT 1 OFFSET 1)"))
    gone = verify_label_audit()
    assert gone["ok"] is False and "removed" in gone["why"]


def test_audit_has_no_message_text(world):
    from src.events import label_audit_rows, record_label_audit
    _labeled(world, "c11", ["health"])
    record_label_audit("open", owner="alice", session_id="c11", labels=["health"],
                       detail={"content": "my blood pressure", "text": "x", "query": "y", "rows": 3})
    rows = label_audit_rows()
    blob = json.dumps(rows)
    assert "blood pressure" not in blob
    assert {r["action"] for r in rows} == {"create", "open"}
    opened = [r for r in rows if r["action"] == "open"][0]
    assert opened["detail"] == {"rows": 3}


def test_label_audit_own_retention(world):
    from src.events import label_audit_rows, prune_events, prune_label_audit, record_label_audit
    record_label_audit("open", owner="alice", session_id="x", labels=["health"], retain_days=30)
    record_label_audit("open", owner="alice", session_id="y", labels=["health"], retain_days=3000)
    old = cdb.utcnow_naive() - timedelta(days=400)
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE events SET ts = :t WHERE kind = 'label_audit'"), {"t": old.isoformat(sep=" ")})
    db = world.db()
    try:
        # Rows are looked at once they pass the catalog's shortest window.
        for r in label_policy.catalog(db):
            r.audit_retention_days = 10
        db.commit()
    finally:
        db.close()
    assert prune_label_audit(budget_seconds=0) == 1
    assert {r["session_id"] for r in label_audit_rows()} == {"y"}
    # The general window never takes a label audit row, however old.
    with world.engine.begin() as conn:
        conn.execute(text("UPDATE events SET ts = :t WHERE kind = 'label_audit'"),
                     {"t": (cdb.utcnow_naive() - timedelta(days=2000)).isoformat(sep=" ")})
    prune_events()
    assert {r["session_id"] for r in label_audit_rows()} == {"y"}


def test_admin_wipe_audited(world):
    from src.events import label_audit_rows
    from src.session_image_cleanup import wipe_every_session
    _labeled(world, "c12", ["health"])
    _labeled(world, "c13", ["health", "legal"])
    _plain(world, "p4")
    db = world.db()
    try:
        wipe_every_session(db)
    finally:
        db.close()
    wiped = sorted((r["labels"], r["detail"]) for r in label_audit_rows(action="admin_wipe"))
    assert wiped == [(["health"], {"chats": 1}), (["health", "legal"], {"chats": 1})]
    assert _raw(world, "SELECT COUNT(*) FROM chat_data_keys") == [(0,)]


def test_delete_shreds_the_chat_key_and_is_audited(world):
    from src.events import label_audit_rows
    sid = _labeled(world, "c14", ["health"])
    assert _raw(world, "SELECT COUNT(*) FROM chat_data_keys WHERE session_id = ?", sid) == [(1,)]
    world.sm.delete_session(sid)
    assert _raw(world, "SELECT COUNT(*) FROM chat_data_keys WHERE session_id = ?", sid) == [(0,)]
    deleted = label_audit_rows(action="delete")
    assert [(r["session_id"], r["detail"]) for r in deleted] == [(sid, {"shredded": True})]


# ── routes ──────────────────────────────────────────────────────────────────

def _client(world, admin=True):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import routes.label_routes as lr
    from src.auth_helpers import require_user
    app = FastAPI()
    world.monkeypatch.setattr(lr, "require_admin", (lambda request: None) if admin else
                              (lambda request: (_ for _ in ()).throw(__import__("fastapi").HTTPException(403))))
    world.monkeypatch.setattr(lr, "_who", lambda request: "root")
    app.include_router(lr.setup_label_routes())
    app.dependency_overrides[require_user] = lambda: "alice"
    return TestClient(app)


def test_label_routes_list_policy_and_refuse(world):
    c = _client(world)
    names = [lab["name"] for lab in c.get("/api/labels").json()["labels"]]
    assert sorted(names) == ["Confidential", "Financial", "Health", "Legal"]
    pol = c.get("/api/labels/policy", params={"labels": "health,financial"}).json()
    assert pol["label_set"] == "financial+health" and pol["export_allowed"] is True
    cat = c.get("/api/admin/labels").json()
    assert {lab["key"] for lab in cat["labels"]} >= {"confidential", "trade_secret"}
    assert "beside the data" in cat["keys"]["simple_warning"]
    assert cat["chain"]["ok"] is True
    # An air-gapped label is on with nothing to wait for: it has its compartment.
    r = c.put("/api/admin/labels/confidential", json={"changes": {"enabled": True}})
    assert r.status_code == 200 and r.json()["enabled"] is True
    # A strict label without its key stays off.
    r = c.put("/api/admin/labels/legal", json={"changes": {"key_mode": "strict", "kek_ref": "env:PANTHEON_NOPE"}})
    assert r.status_code == 400
    # Every control, on Health too.
    r = c.put("/api/admin/labels/health", json={"changes": {"cloud_policy": "baa_only", "retention_days": 365}})
    assert r.status_code == 200 and r.json()["cloud_policy"] == "baa_only"
    assert c.post("/api/admin/labels", json={"name": "Research"}).json()["enabled"] is False
    assert c.post("/api/admin/labels/rotate-key").status_code == 200
    audit = c.get("/api/admin/labels/audit").json()
    assert {r["action"] for r in audit["rows"]} >= {"catalog_change", "key_rotate"}
    csv_ = c.get("/api/admin/labels/audit", params={"format": "csv"})
    assert csv_.status_code == 200 and csv_.text.startswith("id,ts,owner")
    assert any(r["action"] == "audit_export" for r in c.get("/api/admin/labels/audit").json()["rows"])


def test_label_admin_routes_are_admin_only(world):
    c = _client(world, admin=False)
    assert c.get("/api/admin/labels").status_code == 403
    assert c.post("/api/admin/labels/rotate-key").status_code == 403
    assert c.get("/api/labels").status_code == 200


def test_a_label_that_is_off_cannot_start_a_chat(world):
    db = world.db()
    try:
        with pytest.raises(label_policy.LabelRefused):
            label_policy.usable_labels(db, ["trade_secret"])
        with pytest.raises(label_policy.LabelRefused):
            label_policy.usable_labels(db, ["no_such_label"])
    finally:
        db.close()


def test_history_opens_a_sealed_compaction_summary_and_audits_the_opening(world):
    import routes.history.history_routes as hr
    from src.events import label_audit_rows
    sid = _labeled(world, "c15", ["health"])
    world.sm.add_message(sid, ChatMessage("assistant", "summary for the model", metadata={"hidden": True}))
    # `_hidden_row_ids` is a closure in the router; drive it through the route.
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    world.monkeypatch.setattr(hr, "SessionLocal", world.db)
    world.monkeypatch.setattr(hr, "_verify_session_owner", lambda request, sid: None)
    world.monkeypatch.setattr(hr, "effective_user", lambda request: "alice")
    app = FastAPI()
    app.include_router(hr.setup_history_routes(world.sm))
    c = TestClient(app)
    _fresh(world)
    got = c.get(f"/api/history/{sid}", params={"limit": 24}).json()
    assert [m["content"] for m in got["history"]] == ["my blood pressure is 150 over 95"]
    assert [r["action"] for r in label_audit_rows(action="open")] == ["open"]
    c.get(f"/api/history/{sid}", params={"limit": 24, "offset": 0})
    assert len(label_audit_rows(action="open")) == 1


# ── the page, under node ────────────────────────────────────────────────────

_DOM = r"""
class El {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {};
    this.dataset = {}; this.listeners = {}; this.className = ''; this._text = ''; this.title = '';
    this.hidden = false; this.style = { props: {}, setProperty(k, v) { this.props[k] = v; } };
    this.classList = { set: new Set(), add: (c) => this.classList.set.add(c),
      remove: (c) => this.classList.set.delete(c), contains: (c) => this.classList.set.has(c) }; }
  get textContent() { return this._text + this.children.map((c) => c.textContent || '').join(''); }
  set textContent(v) { this._text = String(v); this.children = []; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k]; }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { for (const c of cs) this.children.push(c); }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  click() { for (const f of this.listeners.click || []) f({ stopPropagation() {} }); }
  removeAttribute(k) { delete this.attrs[k]; }
}
globalThis.window = { location: { origin: 'http://x' } };
globalThis.document = { title: 'Pantheon Chat', createElement: (t) => new El(t),
  createElementNS: (ns, t) => new El(t) };
"""

_CASES = r"""
const m = await import(process.argv[2]);
const info = { label_set: 'financial+health', summary: 'cloud models allowed with notice, kept apart from shared memory',
  color_token: '--label-health',
  labels: [{ key: 'health', name: 'Health', color_token: '--label-health', level: 2 },
           { key: 'financial', name: 'Financial', color_token: '--label-financial', level: 1 }] };
const out = {};
const banner = new (document.createElement('div').constructor)('div');
let opened = null;
m.renderLabelBanner(banner, info, { onOpen: (i) => { opened = i.label_set; } });
out.bannerHidden = banner.hidden;
out.bannerRole = banner.attrs.role;
out.bannerText = banner.textContent;
out.bannerButtons = banner.children.map((c) => c.className);
out.bannerColor = banner.style.props['--chat-label-color'];
banner.children[0].click();
out.opened = opened;
m.renderLabelBanner(banner, null);
out.clearedHidden = banner.hidden;
out.prefix = m.labelPrefix(info);
out.tab = m.browserTitle('Blood test', info);
out.tabPlain = m.browserTitle('Blood test', null);
m.paintBrowserTitle('Blood test', info);
out.docTitle = document.title;
const badges = m.labelBadges({ labels: info });
out.badgeNames = badges.children.filter((c) => c.className === 'chat-label-name').map((c) => c.textContent);
out.badgeAria = badges.attrs['aria-label'];
out.noBadges = m.labelBadges({ id: 'x' });
out.note = m.notificationFor(info, 'reply');
out.noteResearch = m.notificationFor(info, 'research');
out.notePlain = m.notificationFor(null);
out.toast = m.toastFor(info);
out.pending = m.pendingInfo(['financial', 'health'],
  [{ key: 'health', name: 'Health', level: 2, color_token: '--label-health' },
   { key: 'financial', name: 'Financial', level: 1, color_token: '--label-financial' }],
  { labels: ['financial', 'health'], summary: 'x, y' });
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_label_banner_titles_and_notifications(tmp_path):
    (tmp_path / "dom.mjs").write_text(_DOM)
    (tmp_path / "toolWindowZOrder.js").write_text("export function topPortalZ() { return 10001; }\n")
    module = tmp_path / "chatLabels.mjs"
    module.write_text("import './dom.mjs';\n" + (ROOT / "static/js/chatLabels.js").read_text())
    runner = tmp_path / "run.mjs"
    runner.write_text(_CASES)
    done = subprocess.run(["node", str(runner), module.as_uri()], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    # test_label_banner_sticky_and_not_dismissable: a note, one button that
    # opens the label menu, nothing that closes it.
    assert out["bannerHidden"] is False and out["bannerRole"] == "note"
    assert out["bannerButtons"] == ["chat-label-banner-btn"]
    assert out["bannerText"] == "Health · Financial: cloud models allowed with notice, kept apart from shared memory"
    assert out["bannerColor"] == "var(--label-health, var(--accent, var(--red)))"
    assert out["opened"] == "financial+health"
    assert out["clearedHidden"] is True
    # test_titles_show_labels_everywhere
    assert out["prefix"] == "[Health · Financial] "
    assert out["tab"] == "[Health · Financial] Blood test" == out["docTitle"]
    assert out["tabPlain"] == "Pantheon Chat"
    assert out["badgeNames"] == ["Health", "Financial"]
    assert out["badgeAria"] == "Labeled Health · Financial."
    assert out["noBadges"] is None
    # test_labeled_notification_has_no_text
    assert out["note"] == {"title": "Response Complete", "body": "A reply is ready in a chat labeled Health · Financial."}
    assert out["noteResearch"]["title"] == "Research Complete"
    assert out["notePlain"] is None
    assert out["toast"] == "Response ready in a chat labeled Health · Financial"
    assert out["pending"]["labels"][0]["name"] == "Health" and out["pending"]["summary"] == "x, y"


def test_banner_is_sticky_and_the_page_wires_labels_in():
    css = (ROOT / "static/style.css").read_text()
    block = css.split(".chat-label-banner {", 1)[1].split("}", 1)[0]
    assert "position: sticky" in block and "top: 0" in block
    html = (ROOT / "static/index.html").read_text()
    banner = html.split('id="chat-label-banner"', 1)[1].split(">", 1)[0]
    assert 'role="note"' in banner
    assert html.index('id="chat-label-banner"') < html.index('id="chat-history"')
    assert 'id="sidebar-new-labeled-chat-btn"' in html and 'id="labels-admin-panel"' in html
    js = (ROOT / "static/js/chatLabels.js").read_text()
    assert "dismiss" not in js.lower().replace("never dismissable", "").replace("not dismissable", "")
    sessions_js = (ROOT / "static/js/sessions.js").read_text()
    assert "from './chatLabels.js'" in sessions_js
    assert "labelBadges(s)" in sessions_js and "paintLabelChrome(" in sessions_js
    assert "fd.append('labels'" in sessions_js
    stream = (ROOT / "static/js/chatStream.js").read_text()
    assert "_labeledWords(sessionId, 'reply')" in stream and "_labeledWords(sessionId, 'research')" in stream
    assert "toastFor(labelInfo(sess))" in stream
    assert "labelBadges({ labels: entry.labels })" in (ROOT / "static/js/search-chat.js").read_text()
    assert "'/static/js/chatLabels.js'" in (ROOT / "static/sw.js").read_text()
    assert "import('./labelsAdmin.js')" in (ROOT / "static/js/admin.js").read_text()
    assert "sidebar-new-labeled-chat-btn" in (ROOT / "static/app.js").read_text()
    for tok in ("--label-health", "--label-financial", "--label-trade-secret"):
        assert css.count(f"{tok}:") == 2, tok   # dark and light
    assert "chat-label" in (ROOT / "static/hairline.css").read_text()
    assert "setup_label_routes(" in (ROOT / "app.py").read_text()


def test_every_theme_gets_label_colours_that_match_the_stylesheet():
    """theme.js sets the label colours per palette; its two sets are style.css's."""
    import re
    css = (ROOT / "static" / "style.css").read_text()
    js = (ROOT / "static" / "js" / "theme.js").read_text()

    def css_set(selector):
        block = css.split(selector + " {", 1)[1].split("}", 1)[0]
        return dict(re.findall(r"--label-([a-z-]+):\s*(#[0-9a-f]{6})", block))

    dark, light = css_set(":root"), css_set(":root.light")
    assert set(dark) == set(light) == {"health", "legal", "financial", "confidential", "trade-secret", "custom"}
    inks = js.split("export const LABEL_INKS = {", 1)[1].split("};", 1)[0]
    for name, want in (("dark", dark), ("light", light)):
        body = inks.split(name + ":", 1)[1].split("}", 1)[0]
        got = dict(re.findall(r"'?([a-z-]+)'?:\s*'(#[0-9a-f]{6})'", body))
        assert got == want, name
    assert "LABEL_INKS.light : LABEL_INKS.dark" in js


def test_label_audit_drops_secret_and_text_keys_outright():
    from src import events
    # Every credential word and every text word the cleaner knows, as keys.
    dropped = {f"my_{w}": "x" for w in events._SECRETISH + events._TEXTISH}
    got = events._label_audit_detail({**dropped, "rows": 3, "controls": ["key_mode", "storage"],
                                      "nested": {**dropped, "provider": "api.openai.com"}})
    assert got == {"rows": 3, "controls": ["key_mode", "storage"],
                   "nested": {"provider": "api.openai.com"}}
    src = (ROOT / "src/events.py").read_text()
    body = src.split("def record_label_audit(", 1)[1].split("\ndef ", 1)[0]
    assert "_label_audit_detail(detail)" in body and "_audit_detail(detail)" not in body.replace("_label_audit_detail(detail)", "")
