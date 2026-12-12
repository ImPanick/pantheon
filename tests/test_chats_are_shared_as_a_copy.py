# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2561`. A chat is shared as a read-only copy.

Team collaboration plan, phase 7, first part (the owner, 2026-12-11:
*"Shared chats, shared IDE access (on select repos/projects) etc…"*). What
holds:

* a chat's owner copies it as it is now; the copy holds each message's
  words, who said it and when, and leaves out the model's reasoning and its
  tool calls; a message sent later is not in it;
* the copy is shared to read, with a person or a group its owner is in;
  someone it does not reach gets *not found*, and no one but its owner can
  share it again or withdraw it;
* a Nobody chat, an air-gapped one and a labeled one are never copied, and an
  empty chat has nothing to copy;
* a copy goes with its chat, when the chat takes a label, and with its
  owner's account, and a person's export lists the copies they shared;
* the chat menu, the Library's Chats tab, *Shared with me* and the inbox's
  link reach it.
"""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import chat_snapshots as cs
from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "static" / "js"

HISTORY = [
    {"role": "user", "content": "What is the plan for Friday?",
     "metadata": {"timestamp": "2026-12-12T10:00:00"}},
    {"role": "assistant", "content": "<think>They want a plan.</think>Ship phase 7 on Friday.",
     "metadata": {"model": "local/qwen3", "timestamp": "2026-12-12T10:00:05",
                  "tool_calls": [{"name": "search", "arguments": {"q": "secret"}}]}},
    {"role": "system", "content": "You are helpful."},
    {"role": "assistant", "content": "summary", "metadata": {"hidden": True}},
]


class Sessions:
    """What the routes ask of the session manager: a chat's saved history."""

    def __init__(self):
        self.chats = {}

    def get_session(self, sid):
        if sid not in self.chats:
            raise KeyError(sid)
        return self.chats[sid]


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.chat_snapshot_routes as routes
    from src import groups, web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    for mod in (cdb, routes):
        monkeypatch.setattr(mod, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    ops = groups.create(manager, "ada", "Ops")["id"]
    groups.add_member(manager, "ada", ops, "bob", "member")
    groups.add_member(manager, "ada", ops, "carol", "member")
    sessions = Sessions()
    yield SimpleNamespace(db=SessionLocal, am=manager, cdb=cdb, ops=ops, sessions=sessions, routes=routes)
    engine.dispose()


def _chat(w, owner, name="Friday plan", history=HISTORY, **extra):
    db = w.db()
    try:
        sid = f"chat-{len(w.sessions.chats) + 1}"
        db.add(w.cdb.Session(id=sid, name=name, endpoint_url="http://local", model="m", owner=owner,
                             owner_id=w.am.account_id(owner), **extra))
        db.commit()
    finally:
        db.close()
    w.sessions.chats[sid] = SimpleNamespace(id=sid, name=name, history=list(history))
    return sid


def _app(w):
    app = FastAPI()
    app.include_router(w.routes.setup_chat_snapshot_routes(w.sessions))
    return app


def _client(w, who):
    return TestClient(as_person(_app(w), who, auth_manager=w.am))


def _copy(w, who, sid):
    res = _client(w, who).post(f"/api/session/{sid}/snapshots")
    assert res.status_code == 200, res.text
    return res.json()


def _count(w):
    db = w.db()
    try:
        return db.query(w.cdb.ChatSnapshot).count()
    finally:
        db.close()


# ── the copy ────────────────────────────────────────────────────────────────

def test_the_owner_copies_the_words_and_leaves_out_reasoning_and_tools(world):
    w = world
    sid = _chat(w, "bob")
    snap = _copy(w, "bob", sid)
    assert snap["role"] == "owner" and snap["chat_id"] == sid and snap["title"] == "Friday plan"
    assert snap["messages"] == [
        {"role": "user", "text": "What is the plan for Friday?", "model": "", "at": "2026-12-12T10:00:00"},
        {"role": "assistant", "text": "Ship phase 7 on Friday.", "model": "local/qwen3",
         "at": "2026-12-12T10:00:05"},
    ]
    assert "think" not in json.dumps(snap) and "secret" not in json.dumps(snap)
    # What is said after the copy is not in it.
    w.sessions.chats[sid].history.append({"role": "user", "content": "And Saturday?"})
    again = _client(w, "bob").get(f"/api/chat-snapshots/{snap['id']}").json()
    assert [m["text"] for m in again["messages"]] == ["What is the plan for Friday?", "Ship phase 7 on Friday."]


def test_only_its_owner_can_copy_a_chat(world):
    w = world
    sid = _chat(w, "bob")
    res = _client(w, "carol").post(f"/api/session/{sid}/snapshots")
    assert res.status_code == 404
    assert _client(w, "carol").post("/api/session/nope/snapshots").status_code == 404
    assert TestClient(as_person(_app(w), None, auth_manager=w.am)).post(
        f"/api/session/{sid}/snapshots").status_code == 401
    assert _count(w) == 0


@pytest.mark.parametrize("name, extra, words", [
    ("Nobody", {}, "keeps nothing"),
    ("Incognito", {}, "keeps nothing"),
    ("Vault", {"compartment": "secret"}, "air-gapped"),
    ("Payroll", {"label_set": "hr"}, "labeled chat"),
])
def test_a_nobody_air_gapped_or_labeled_chat_is_never_copied(world, name, extra, words):
    w = world
    sid = _chat(w, "bob", name=name, **extra)
    res = _client(w, "bob").post(f"/api/session/{sid}/snapshots")
    assert res.status_code == 409 and words in res.json()["detail"]
    assert _count(w) == 0


def test_an_empty_chat_has_nothing_to_copy_and_a_huge_one_is_exported_instead(world, monkeypatch):
    w = world
    empty = _chat(w, "bob", history=[{"role": "system", "content": "hi"}])
    res = _client(w, "bob").post(f"/api/session/{empty}/snapshots")
    assert res.status_code == 409 and "no messages" in res.json()["detail"]
    monkeypatch.setattr(cs, "MAX_BYTES", 40)
    res = _client(w, "bob").post(f"/api/session/{_chat(w, 'bob')}/snapshots")
    assert res.status_code == 413 and "Export it instead" in res.json()["detail"]
    assert _count(w) == 0


# ── who reads it ────────────────────────────────────────────────────────────

def test_a_copy_reaches_whom_it_is_shared_with_and_no_one_else(world):
    w = world
    snap = _copy(w, "bob", _chat(w, "bob"))
    url = f"/api/chat-snapshots/{snap['id']}"
    for who in ("carol", "dave", "ada"):
        assert _client(w, who).get(url).status_code == 404, who
    bob = _client(w, "bob")
    shares = bob.post(f"{url}/shares", json={"name": "carol"}).json()["shares"]
    assert [s["name"] for s in shares] == ["carol"]
    seen = _client(w, "carol").get(url).json()
    assert seen["role"] == "viewer" and seen["owner"] == "bob" and "chat_id" not in seen
    assert len(seen["messages"]) == 2
    assert _client(w, "dave").get(url).status_code == 404
    # A copy is read only, and only its owner shares or withdraws it.
    refused = bob.post(f"{url}/shares", json={"name": "dave", "role": "editor"})
    assert refused.status_code == 400 and "read only" in refused.json()["detail"]
    carol = _client(w, "carol")
    assert carol.post(f"{url}/shares", json={"name": "dave"}).status_code == 403
    assert carol.delete(url).status_code == 403
    assert carol.get(f"{url}/shares").status_code == 403
    # Taking the share back ends carol's reading.
    gone = bob.delete(f"{url}/shares/{shares[0]['id']}").json()["shares"]
    assert gone == [] and carol.get(url).status_code == 404


def test_a_copy_shared_with_a_group_reaches_its_members(world):
    w = world
    snap = _copy(w, "bob", _chat(w, "bob"))
    url = f"/api/chat-snapshots/{snap['id']}"
    bob = _client(w, "bob")
    assert bob.post(f"{url}/shares", json={"group": w.ops}).status_code == 200
    assert _client(w, "carol").get(url).status_code == 200
    assert _client(w, "ada").get(url).status_code == 200
    assert _client(w, "dave").get(url).status_code == 404
    # Someone else's group is not found.
    assert _client(w, "dave").post(f"/api/session/{_chat(w, 'dave')}/snapshots").status_code == 200
    theirs = _client(w, "dave").get("/api/chat-snapshots").json()["mine"][0]["id"]
    res = _client(w, "dave").post(f"/api/chat-snapshots/{theirs}/shares", json={"group": w.ops})
    assert res.status_code == 404


def test_the_listing_shows_mine_and_what_was_shared_with_me(world):
    w = world
    snap = _copy(w, "bob", _chat(w, "bob"))
    _client(w, "bob").post(f"/api/chat-snapshots/{snap['id']}/shares", json={"name": "carol"})
    mine = _client(w, "bob").get("/api/chat-snapshots").json()
    assert mine["shared"] == []
    assert [(m["id"], m["shared_with"], m["message_count"], m["chat_id"]) for m in mine["mine"]] == \
        [(snap["id"], 1, 2, snap["chat_id"])]
    theirs = _client(w, "carol").get("/api/chat-snapshots").json()
    assert theirs["mine"] == []
    assert [(s["id"], s["owner"], s["role"]) for s in theirs["shared"]] == [(snap["id"], "bob", "viewer")]
    assert _client(w, "dave").get("/api/chat-snapshots").json() == {"mine": [], "shared": []}


# ── when a copy goes ────────────────────────────────────────────────────────

def test_withdrawing_a_copy_ends_every_share_of_it(world):
    w = world
    snap = _copy(w, "bob", _chat(w, "bob"))
    url = f"/api/chat-snapshots/{snap['id']}"
    bob = _client(w, "bob")
    bob.post(f"{url}/shares", json={"name": "carol"})
    assert bob.delete(url).json() == {"deleted": snap["id"]}
    assert _client(w, "carol").get(url).status_code == 404
    assert _count(w) == 0
    db = w.db()
    try:
        grants = db.query(w.cdb.Grant).filter(w.cdb.Grant.kind == "snapshot").all()
        assert grants and all(g.revoked_at is not None for g in grants)
    finally:
        db.close()


def test_a_copy_goes_with_its_chat_and_when_the_chat_takes_a_label(world):
    w = world
    first = _chat(w, "bob")
    _copy(w, "bob", first)
    second = _chat(w, "bob", name="Second")
    _copy(w, "bob", second)
    _copy(w, "bob", second)
    db = w.db()
    try:
        assert cs.chat_gone(db, second, "bob") == 2
        db.commit()
    finally:
        db.close()
    assert _count(w) == 1
    deleting = (ROOT / "core" / "session_manager.py").read_text()
    assert "chat_gone(db, session_id, getattr(db_session, \"owner\", None))" in deleting
    labeling = (ROOT / "src" / "chat_labels.py").read_text()
    assert "if want_add:\n" in labeling and "chat_gone(db, session_id, owner)" in labeling


def test_erasing_an_account_takes_its_copies_and_its_export_lists_them(world):
    from src import access, account_data
    w = world
    snap = _copy(w, "bob", _chat(w, "bob"))
    _client(w, "bob").post(f"/api/chat-snapshots/{snap['id']}/shares", json={"name": "carol"})
    bob_id = w.am.account_id("bob")
    exported = cs.export_for(bob_id)
    assert [(e["id"], e["message_count"], e["shared_with"]) for e in exported] == [(snap["id"], 2, ["carol"])]
    assert "messages" not in exported[0]
    access.forget_account(bob_id)
    assert cs.forget_account(bob_id) == 1 and _count(w) == 0
    assert _client(w, "carol").get("/api/chat-snapshots").json()["shared"] == []
    erase = (ROOT / "routes" / "auth_routes.py").read_text()
    assert "forget_copies(account_id)" in erase and '"chat_snapshots"' in erase
    assert "_export_chat_snapshots(zf, name, auth_manager, manifest)" in \
        (ROOT / "src" / "account_data.py").read_text()
    assert account_data


def test_an_owner_whose_account_is_gone_reads_as_a_former_member(world, monkeypatch):
    from src import access
    w = world
    snap = _copy(w, "bob", _chat(w, "bob"))
    _client(w, "bob").post(f"/api/chat-snapshots/{snap['id']}/shares", json={"name": "carol"})
    monkeypatch.setattr(access, "name_of", lambda account_id: None)
    seen = _client(w, "carol").get(f"/api/chat-snapshots/{snap['id']}").json()
    assert seen["owner"] == "Former member"


# ── the screens ─────────────────────────────────────────────────────────────

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


@needs_node
def test_the_copy_names_who_said_what(tmp_path):
    # The module alone, beside stand-ins for the two it imports: what is
    # tested is how it names and draws a message, not the dialog.
    shutil.copy(JS / "chatSnapshots.js", tmp_path / "chatSnapshots.js")
    (tmp_path / "markdown.js").write_text(
        "export default { mdToHtml: (s) => '<p>' + String(s).replace(/</g, '&lt;') + '</p>' };\n")
    (tmp_path / "shareDialog.js").write_text("export function openShareDialog() {}\n")
    case = tmp_path / "case.mjs"
    case.write_text(
        "const m = await import('./chatSnapshots.js');\n"
        "const mine = { role: 'owner', owner: null, taken_at: '2026-12-12T10:00:00Z' };\n"
        "const theirs = { role: 'viewer', owner: 'bob', taken_at: null };\n"
        "console.log(JSON.stringify({\n"
        "  mineLine: m.copyLine(mine), theirLine: m.copyLine(theirs),\n"
        "  me: m.speaker({ role: 'user' }, mine), them: m.speaker({ role: 'user' }, theirs),\n"
        "  model: m.speaker({ role: 'assistant', model: 'local/qwen3' }, mine),\n"
        "  bare: m.speaker({ role: 'assistant', model: '' }, mine),\n"
        "  html: m.messageHtml({ role: 'assistant', model: '<b>x</b>', text: 'hi' }, mine),\n"
        "  route: m.ROUTE.exec('#/chats/shared/abc123')?.[1] || null,\n"
        "  notRoute: m.ROUTE.test('#/chats/shared/'),\n"
        "}));\n")
    proc = subprocess.run(["node", str(case)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert out["mineLine"].startswith("Your chat as it was on ")
    assert out["mineLine"].endswith("Messages sent later aren't in this copy.")
    assert out["theirLine"] == "bob's chat as it was. Messages sent later aren't in this copy."
    assert (out["me"], out["them"], out["model"], out["bare"]) == ("You", "bob", "qwen3", "Assistant")
    assert "doclib-chat-bubble-row assistant" in out["html"] and "<b>x</b>" not in out["html"]
    assert out["route"] == "abc123" and out["notRoute"] is False


def test_the_screens_are_wired():
    from src import access
    assert "snapshot" in access.KINDS and access.LINKS["snapshot"] == "#/chats/shared/{ref}"
    sessions = (JS / "sessions.js").read_text()
    assert "shareChatCopy({ id: s.id, name: s.name })" in sessions or \
        "shareChatCopy({id: s.id, name: s.name})" in sessions
    assert "Share a copy…" in sessions and r"/^\/chats\/shared\//.test(hashId)" in sessions
    library = (JS / "documentLibrary.js").read_text()
    assert "doclib-shared-chats" in library and "doclib-my-chat-copies" in library
    assert "openSnapshot(snap.id)" in library and "drawMyCopies(" in library
    shared = (JS / "sharedWithMe.js").read_text()
    assert "'/api/chat-snapshots'" in shared
    app = (ROOT / "app.py").read_text()
    assert "setup_chat_snapshot_routes(session_manager)" in app
    css = (ROOT / "static" / "style.css").read_text()
    for cls in (".chat-snap-dlg", ".chat-snap-msgs", ".chat-snap-actions"):
        assert cls in css
