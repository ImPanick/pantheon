# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2562`. People take part in a chat, live.

Team collaboration plan, phase 7, second part (the owner, 2026-12-11:
*"Shared chats, shared IDE access (on select repos/projects) etc…"*). What
holds:

* a chat's owner brings a person, or a group they are in, into the chat, to
  read it as it goes or to send to it; anyone it does not reach gets *not
  found*, and only the owner changes who is in it;
* everyone reads each message with who sent it, *You* for their own and
  *Former member* once an account is gone; the model's reasoning stays out;
* a watch answers as soon as there is something new, and ends once the share
  is taken back;
* someone who may send sends through the owner's own chat route, on the
  chat's model only where the whole install shares it, never on the owner's
  own key; a Nobody turn, a file and Compare are refused, their turn reads
  nothing personal of theirs into the chat, and only one answer runs at a
  time;
* a turn on a paid model is logged to its sender against the group the chat
  reached them through, which refuses once its month is spent; a local model
  and the owner's own turns charge nothing;
* a Nobody or air-gapped chat takes no one in (a labeled one does, through
  a key wrapped for each person: `tests/test_a_label_opens_only_by_wrapped_key.py`),
  and a chat with people in it can't take a label or become a Nobody chat;
* deleting the chat ends every share; what someone wrote stays when they go,
  and their export lists it;
* the chat menu, the Library, *Shared with me*, the inbox's link and the
  chat's own bubbles reach and show it.
"""
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

from src import chat_participants as cp
from tests.helpers.signed_in import as_person, signed_in
from tests.helpers.sqlite_db import make_temp_sqlite

ROOT = Path(__file__).resolve().parent.parent
JS = ROOT / "static" / "js"
CLOUD = "https://api.openai.com/v1/chat/completions"
LOCAL = "http://localhost:1234/v1/chat/completions"


class Sessions:
    def __init__(self):
        self.chats = {}

    def get_session(self, sid):
        if sid not in self.chats:
            raise KeyError(sid)
        return self.chats[sid]


@pytest.fixture
def world(monkeypatch, tmp_path):
    import core.database as cdb
    import routes.chat_participant_routes as routes
    import routes.session_routes as session_routes
    from src import groups, web_push
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    for mod in (cdb, routes, session_routes):
        monkeypatch.setattr(mod, "SessionLocal", SessionLocal)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=("bob", "carol", "dave"))
    monkeypatch.setattr(web_push, "has_devices", lambda owner: False)
    monkeypatch.setattr(web_push, "_run_soon", lambda coro: coro.close())
    ops = groups.create(manager, "ada", "Ops")["id"]
    groups.add_member(manager, "ada", ops, "bob", "member")
    groups.add_member(manager, "ada", ops, "carol", "member")
    yield SimpleNamespace(db=SessionLocal, am=manager, cdb=cdb, ops=ops, sessions=Sessions(),
                          routes=routes)
    engine.dispose()


def _chat(w, owner, name="Friday plan", url=LOCAL, **extra):
    db = w.db()
    try:
        sid = f"chat-{len(w.sessions.chats) + 1}"
        db.add(w.cdb.Session(id=sid, name=name, endpoint_url=url, model="m", owner=owner,
                             owner_id=w.am.account_id(owner), **extra))
        db.commit()
    finally:
        db.close()
    w.sessions.chats[sid] = SimpleNamespace(id=sid, name=name, owner=owner, endpoint_url=url, model="m",
                                            history=[
        {"role": "user", "content": "What is the plan?", "metadata": {"timestamp": "2026-12-12T10:00:00"}},
        {"role": "assistant", "content": "<think>hm</think>Ship on Friday.", "metadata": {"model": "local/qwen3"}},
    ])
    return sid


def _client(w, who):
    app = FastAPI()
    app.include_router(w.routes.setup_chat_participant_routes(w.sessions))
    return TestClient(as_person(app, who, auth_manager=w.am))


def _bring(w, sid, role="viewer", owner="bob", **who):
    res = _client(w, owner).post(f"/api/session/{sid}/participants", json={"role": role, **who})
    assert res.status_code == 200, res.text
    return res.json()["shares"]


# ── who is in the chat ──────────────────────────────────────────────────────

def test_the_owner_brings_people_in_to_read_or_to_send(world):
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "viewer", name="carol")
    shares = _bring(w, sid, "editor", name="dave")
    assert sorted((s["name"], s["role"]) for s in shares) == [("carol", "viewer"), ("dave", "editor")]
    url = f"/api/shared-chats/{sid}"
    assert _client(w, "carol").get(url).json()["role"] == "viewer"
    assert _client(w, "dave").get(url).json()["role"] == "editor"
    assert _client(w, "bob").get(url).json()["role"] == "owner"
    assert _client(w, "ada").get(url).status_code == 404
    # Only its owner changes who is in it; to anyone else the list is not theirs.
    assert _client(w, "dave").post(f"/api/session/{sid}/participants",
                                   json={"name": "ada"}).status_code == 403
    assert _client(w, "ada").get(f"/api/session/{sid}/participants").status_code == 404
    assert _client(w, "bob").post(f"/api/session/{sid}/participants",
                                  json={"name": "ada", "role": "manager"}).status_code == 400
    listed = _client(w, "dave").get("/api/shared-chats").json()["shared"]
    assert [(c["id"], c["owner"], c["role"]) for c in listed] == [(sid, "bob", "editor")]
    assert _client(w, "bob").get("/api/shared-chats").json()["shared"] == []


def test_a_group_brings_in_its_members(world):
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "editor", group=w.ops)
    for who in ("carol", "ada"):
        assert _client(w, who).get(f"/api/shared-chats/{sid}").json()["role"] == "editor"
    assert _client(w, "dave").get(f"/api/shared-chats/{sid}").status_code == 404


@pytest.mark.parametrize("name,extra", [
    ("Nobody", {}),
    ("Friday plan", {"compartment": "vault"}),
])
def test_a_nobody_or_air_gapped_chat_takes_no_one_in(world, name, extra):
    w = world
    sid = _chat(w, "bob", name=name, **extra)
    res = _client(w, "bob").post(f"/api/session/{sid}/participants", json={"name": "carol"})
    assert res.status_code == 409


def test_taking_someone_out_ends_their_watch(world):
    w = world
    sid = _chat(w, "bob")
    share = _bring(w, sid, "viewer", name="carol")[0]
    assert _client(w, "carol").get(f"/api/shared-chats/{sid}/watch?wait=0").status_code == 200
    res = _client(w, "bob").delete(f"/api/session/{sid}/participants/{share['id']}")
    assert res.status_code == 200 and res.json()["shares"] == []
    assert _client(w, "carol").get(f"/api/shared-chats/{sid}/watch?wait=0").status_code == 404


# ── what everyone reads ─────────────────────────────────────────────────────

def test_everyone_reads_who_said_what(world, monkeypatch):
    from src import access
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "editor", name="carol")
    w.sessions.chats[sid].history.append(
        {"role": "user", "content": "I can take Friday.",
         "metadata": {"author_id": w.am.account_id("carol"), "timestamp": "2026-12-12T10:01:00"}})
    seen = _client(w, "carol").get(f"/api/shared-chats/{sid}").json()
    assert [(m["role"], m.get("author"), m["text"]) for m in seen["messages"]] == [
        ("user", "bob", "What is the plan?"),
        ("assistant", None, "Ship on Friday."),
        ("user", "You", "I can take Friday."),
    ]
    assert seen["owner"] == "bob" and seen["count"] == 3 and "think" not in json.dumps(seen)
    later = _client(w, "carol").get(f"/api/shared-chats/{sid}?after=2").json()
    assert [m["text"] for m in later["messages"]] == ["I can take Friday."]
    mine = _client(w, "bob").get(f"/api/shared-chats/{sid}").json()
    assert mine["messages"][0]["author"] == "You" and mine["messages"][2]["author"] == "carol"
    # Once carol's account is gone, her words stay and read as a former member's.
    real = access.name_of
    monkeypatch.setattr(access, "name_of",
                        lambda a: None if a == w.am.account_id("carol") else real(a))
    assert cp.entries(w.sessions.chats[sid].history, _row(w, sid), "bob")[2]["author"] == "Former member"
    assert cp.author_name(w.am.account_id("carol"), "bob") == "Former member"


def _row(w, sid):
    db = w.db()
    try:
        return db.query(w.cdb.Session).filter(w.cdb.Session.id == sid).first()
    finally:
        db.close()


def test_a_watch_answers_once_something_is_new(world, monkeypatch):
    from src import agent_runs
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "viewer", name="carol")
    carol = _client(w, "carol")
    quiet = carol.get(f"/api/shared-chats/{sid}/watch?after=2&wait=0").json()
    assert quiet["messages"] == [] and quiet["running"] is False
    monkeypatch.setattr(agent_runs, "is_active", lambda s: s == sid)
    started = carol.get(f"/api/shared-chats/{sid}/watch?after=2&running=0&wait=5").json()
    assert started["running"] is True and started["messages"] == []
    w.sessions.chats[sid].history.append({"role": "assistant", "content": "And Saturday too."})
    more = carol.get(f"/api/shared-chats/{sid}/watch?after=2&running=1&wait=5").json()
    assert [m["text"] for m in more["messages"]] == ["And Saturday too."]


# ── sending ─────────────────────────────────────────────────────────────────

def _probe(w, who):
    from routes.chat_routes import _verify_sender
    app = FastAPI()

    @app.get("/probe/{sid}")
    def probe(sid: str, request: Request):
        return {"guest": _verify_sender(request, sid)}
    return TestClient(as_person(app, who, auth_manager=w.am))


def test_only_the_owner_and_those_who_may_send_reach_the_chat_route(world):
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "viewer", name="carol")
    _bring(w, sid, "editor", name="dave")
    assert _probe(w, "bob").get(f"/probe/{sid}").json() == {"guest": False}
    assert _probe(w, "dave").get(f"/probe/{sid}").json() == {"guest": True}
    assert _probe(w, "carol").get(f"/probe/{sid}").status_code == 404
    assert _probe(w, "ada").get(f"/probe/{sid}").status_code == 404


def _endpoint(w, eid, base, owner=None):
    db = w.db()
    try:
        db.add(w.cdb.ModelEndpoint(id=eid, name=eid, base_url=base, is_enabled=True, owner=owner))
        db.commit()
    finally:
        db.close()


def test_a_guest_turn_runs_only_on_a_model_the_install_shares(world):
    from fastapi import HTTPException
    from routes.chat_routes import _refuse_guest_turn
    w = world
    sid = _chat(w, "bob", url=CLOUD)
    sess = w.sessions.chats[sid]
    _endpoint(w, "ep-bob", "https://api.openai.com/v1", owner="bob")
    with pytest.raises(HTTPException) as e:
        _refuse_guest_turn(sess, "dave", incognito=False, attachments=False, compare=False)
    assert e.value.status_code == 409 and "only its owner can use" in e.value.detail
    db = w.db()
    db.query(w.cdb.ModelEndpoint).delete()
    db.commit()
    db.close()
    _endpoint(w, "ep-install", "https://api.openai.com/v1")
    _refuse_guest_turn(sess, "dave", incognito=False, attachments=False, compare=False)
    for kw, status in (({"incognito": True}, 409), ({"attachments": True}, 400), ({"compare": True}, 400)):
        args = {"incognito": False, "attachments": False, "compare": False, **kw}
        with pytest.raises(HTTPException) as e:
            _refuse_guest_turn(sess, "dave", **args)
        assert e.value.status_code == status
    assert cp.model_refusal(SimpleNamespace(endpoint_url="", model="", owner="bob"), "dave")


def test_a_guest_turn_keeps_nothing_personal_and_one_answer_runs_at_a_time():
    assert not any((cp.GUEST.shared_memory_read, cp.GUEST.rag, cp.GUEST.style_profile,
                    cp.GUEST.cross_chat_tools, cp.GUEST.skill_learning))
    route = (ROOT / "routes" / "chat_routes.py").read_text()
    assert "turn_policy = turn_policy.stricter(_participants.GUEST)" in route
    assert "agent_runs.is_active(session) and await asyncio.to_thread(_participants.shared_now, session)" in route
    assert route.count("and not _guest_turn   # `B2562`") == 2
    assert '**({"author_id": _participants.account_id_of(owner)} if _guest_turn else {})' in route
    helpers = (ROOT / "routes" / "chat_helpers.py").read_text()
    assert 'user_meta = {**(user_meta or {}), "author_id": author_id}' in helpers
    assert "charge, session_id, owner" in helpers


def test_who_sent_a_message_is_kept_on_its_row(world, tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from core.database import _migrate_add_chat_author_column
    from core.session_manager import _author_of
    assert _author_of(SimpleNamespace(metadata={"author_id": "acc-1"})) == "acc-1"
    assert _author_of(SimpleNamespace(metadata=None)) is None
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE chat_messages (id VARCHAR PRIMARY KEY, content TEXT)"))
    _migrate_add_chat_author_column(engine)
    _migrate_add_chat_author_column(engine)
    assert "author_id" in {c["name"] for c in inspect(engine).get_columns("chat_messages")}
    engine.dispose()
    manager = (ROOT / "core" / "session_manager.py").read_text()
    assert manager.count("author_id=_author_of(message),") == 2


# ── who pays ────────────────────────────────────────────────────────────────

def _spend(w):
    db = w.db()
    try:
        return [(r.account_id, r.tokens, r.source, r.ref) for r in db.query(w.cdb.GroupSpend).all()]
    finally:
        db.close()


def test_a_paid_turn_is_charged_to_the_group_the_chat_reached_them_through(world):
    w = world
    sid = _chat(w, "bob", url=CLOUD)
    _bring(w, sid, "editor", group=w.ops)
    assert cp.charge(sid, "carol", CLOUD, 120) == 120
    assert cp.charge(sid, "bob", CLOUD, 50) == 0      # the owner's own turn
    assert cp.charge(sid, "carol", LOCAL, 50) == 0    # a local model has no cap
    assert _spend(w) == [(w.am.account_id("carol"), 120, "chat", sid)]
    assert cp.tokens_of({"input_tokens": 10, "output_tokens": 5,
                         "earlier_runs": [{"input_tokens": 3, "output_tokens": "x"}]}) == 18
    db = w.db()
    db.query(w.cdb.Group).filter(w.cdb.Group.id == w.ops).update({"budget_tokens": 100})
    db.commit()
    db.close()
    ok, why = cp.may_send(sid, "carol", CLOUD)
    assert not ok and "Ops" in why
    assert cp.may_send(sid, "carol", LOCAL) == (True, "")


def test_someone_brought_in_by_name_charges_no_group(world):
    w = world
    sid = _chat(w, "bob", url=CLOUD)
    _bring(w, sid, "editor", name="dave")
    assert cp.charge(sid, "dave", CLOUD, 40) == 0 and _spend(w) == []
    assert cp.may_send(sid, "dave", CLOUD) == (True, "")


# ── guards and endings ──────────────────────────────────────────────────────

def test_a_chat_with_people_in_it_takes_no_label_and_never_becomes_a_nobody_chat(world):
    from src.chat_labels import LabelRefused, change_labels
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "viewer", name="carol")
    db = w.db()
    try:
        with pytest.raises(LabelRefused) as e:
            change_labels(db, sid, owner="bob", add=["confidential"])
        assert "Other people are in this chat" in str(e.value)
    finally:
        db.close()
    assert cp.shared_now(sid) is True
    rename = (ROOT / "routes" / "session_routes.py").read_text()
    assert "if is_nobody_session_name(name):" in rename and "if shared_now(sid):" in rename


def test_deleting_the_chat_ends_every_share(world):
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "viewer", name="carol")
    _bring(w, sid, "editor", group=w.ops)
    db = w.db()
    try:
        assert cp.chat_gone(db, _row(w, sid), "bob") == 2
        db.commit()
    finally:
        db.close()
    assert cp.shared_now(sid) is False
    assert _client(w, "carol").get(f"/api/shared-chats/{sid}").status_code == 404
    assert "_no_one_in_it(db, db_session" in (ROOT / "core" / "session_manager.py").read_text()


def test_what_someone_wrote_stays_and_their_export_lists_it(world):
    w = world
    sid = _chat(w, "bob")
    _bring(w, sid, "editor", name="carol")
    carol = w.am.account_id("carol")
    db = w.db()
    try:
        db.add(w.cdb.ChatMessage(id="m-1", session_id=sid, role="user", content="I can take Friday.",
                                 author_id=carol))
        db.add(w.cdb.ChatMessage(id="m-2", session_id=sid, role="user", content="Thanks.", author_id=None))
        db.commit()
    finally:
        db.close()
    out = cp.export_for(carol)
    assert [(c["chat_id"], c["owner"], [m["text"] for m in c["messages"]]) for c in out] == \
        [(sid, "bob", ["I can take Friday."])]
    assert cp.export_for(w.am.account_id("bob")) == []
    assert "_export_chats_joined(zf, name, auth_manager, manifest)" in \
        (ROOT / "src" / "account_data.py").read_text()


# ── the screens ─────────────────────────────────────────────────────────────

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


@needs_node
def test_the_pane_names_who_said_what(tmp_path):
    shutil.copy(JS / "sharedChats.js", tmp_path / "sharedChats.js")
    (tmp_path / "markdown.js").write_text(
        "export default { mdToHtml: (s) => '<p>' + String(s).replace(/</g, '&lt;') + '</p>' };\n")
    (tmp_path / "shareDialog.js").write_text("export function openShareDialog(o) { return o; }\n")
    (tmp_path / "apolloPaneModel.js").write_text("export function sseEvents(b) { return { events: [], rest: b }; }\n")
    (tmp_path / "chatLabels.js").write_text(   # `B2563`: the cloud notice
        "export const cloudNoticeTitle = () => '';\nexport const sendToProvider = async () => ({});\n")
    case = tmp_path / "case.mjs"
    case.write_text(
        "const m = await import('./sharedChats.js');\n"
        "console.log(JSON.stringify({\n"
        "  you: m.speaker({ role: 'user', author: 'You' }),\n"
        "  them: m.speaker({ role: 'user', author: 'carol' }),\n"
        "  gone: m.speaker({ role: 'user' }),\n"
        "  model: m.speaker({ role: 'assistant', model: 'local/qwen3' }),\n"
        "  other: m.messageHtml({ role: 'user', author: 'carol', text: 'hi' }),\n"
        "  mine: m.messageHtml({ role: 'user', author: 'You', text: 'hi' }),\n"
        "  owner: m.chatLine({ role: 'owner', running: false }),\n"
        "  reader: m.chatLine({ role: 'viewer', owner: 'bob', running: false }),\n"
        "  busy: m.chatLine({ role: 'editor', owner: 'bob', running: true }),\n"
        "  route: m.ROUTE.exec('#/chats/live/abc')?.[1] || null,\n"
        "  share: m.shareChat({ id: 'c1', name: 'Plan' }),\n"
        "  sealed: m.shareChat({ id: 'c2', name: 'Plan', labeled: true }).lead,\n"
        "}));\n")
    proc = subprocess.run(["node", str(case)], capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout)
    assert (out["you"], out["them"], out["gone"], out["model"]) == ("You", "carol", "Former member", "qwen3")
    assert "user other" in out["other"] and "user other" not in out["mine"]
    assert out["owner"] == "Your chat. Everyone in it sees what you send."
    assert out["reader"] == "bob's chat. You can read it as it goes."
    assert out["busy"] == "bob's chat. An answer is coming…"
    assert out["route"] == "abc"
    assert out["share"]["roles"] == ["viewer", "editor"]
    assert out["share"]["roleWords"]["editor"] == "Can read and send"
    assert out["share"]["url"] == "/api/session/c1/participants"
    assert "never on your own key" in out["share"]["lead"]
    assert out["sealed"].startswith("A labeled chat goes to people by name")


def test_the_screens_are_wired():
    from src import access
    assert "chat" in access.KINDS and access.LINKS["chat"] == "#/chats/live/{ref}"
    assert "setup_chat_participant_routes(session_manager)" in (ROOT / "app.py").read_text()
    sessions = (JS / "sessions.js").read_text()
    assert "shareChat({ id: s.id, name: s.name, labeled: !!labelInfo(s) })" in sessions and "openSharedChat(s.id)" in sessions
    assert "Share with people…" in sessions and r"/^\/chats\/live\//.test(hashId)" in sessions
    library = (JS / "documentLibrary.js").read_text()
    assert "doclib-live-chats" in library and "openSharedChat(c.id)" in library
    shared = (JS / "sharedWithMe.js").read_text()
    assert "liveChats: { url: '/api/shared-chats'" in shared
    assert "roleWords: words = null" in (JS / "shareDialog.js").read_text()
    renderer = (JS / "chatRenderer.js").read_text()
    assert "role === 'user' && metadata?.author" in renderer
    history = (ROOT / "routes" / "history" / "history_routes.py").read_text()
    assert history.count("_with_authors(request, _with_current_upload_names(request, history_dict))") == 2
