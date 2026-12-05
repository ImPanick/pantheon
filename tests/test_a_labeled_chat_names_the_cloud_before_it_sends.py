# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2416`-`B2420`: a labeled chat names the cloud before it sends.

Phase 4 of the chat tags and labels plan. A labeled chat's labels decide how
far its turns may reach (the strictest wins): ``local_only`` keeps every call
on this server; ``baa_only`` lets a cloud endpoint through only where an admin
marked a BAA on file; ``allow`` lets a cloud provider through once the chat's
owner has read the notice naming it for that chat. The notice is a card above
the composer ("Send to <provider>" / "Switch to a local model"); the message
waits in the box. Every reply in a labeled chat carries a badge saying where
it was answered. What left, what was refused and what was named are in the
label audit, with no word of the chat.

Driven: the real guard, label policy, disclosure records, routes and save
path over a real SQLite file; the page's pieces under node with a small DOM.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import types
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from core.models import ChatMessage
from src import label_crypto, route_locality
from src.route_locality import DisclosureRequired, RouteRefused

ROOT = Path(__file__).resolve().parents[1]
OPENAI = "https://api.openai.com/v1"
ANTHROPIC = "https://api.anthropic.com/v1"
LOCAL = "http://127.0.0.1:1234/v1"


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
    for mod in (smod, lr):
        if hasattr(mod, "SessionLocal"):
            monkeypatch.setattr(mod, "SessionLocal", factory)
    monkeypatch.setattr(label_crypto, "_app_key", lambda: b"test-app-key-" * 4)
    label_crypto.forget_cached_keys()
    sm = smod.SessionManager.__new__(smod.SessionManager)
    sm.sessions = {}
    yield types.SimpleNamespace(engine=engine, db=factory, sm=sm, monkeypatch=monkeypatch)
    label_crypto.forget_cached_keys()


def _chat(world, sid, labels=None, owner="alice", url=OPENAI):
    world.sm.create_session(sid, "Doctor visit", url, "m", owner=owner, labels=labels or None)
    world.sm.add_message(sid, ChatMessage("user", "my blood pressure is 150 over 95"))
    return sid


def _set_cloud(world, key, policy):
    db = world.db()
    try:
        from src.label_policy import catalog
        catalog(db)
        db.query(cdb.SensitivityLabel).filter(cdb.SensitivityLabel.key == key).update(
            {"cloud_policy": policy})
        db.commit()
    finally:
        db.close()


def _endpoint(world, url, *, baa=False, ep_id="ep-cloud"):
    db = world.db()
    try:
        db.add(cdb.ModelEndpoint(id=ep_id, name="Cloud", base_url=url, is_enabled=True,
                                 endpoint_kind="api", baa_on_file=baa))
        db.commit()
    finally:
        db.close()


def _guard(world, sid, owner="alice"):
    from src.chat_labels import route_guard
    db = world.db()
    try:
        return route_guard(db, sid, owner)
    finally:
        db.close()


def _audit(action):
    from src.events import label_audit_rows
    return label_audit_rows(action=action)


def _client(world, user="alice"):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient

    import routes.label_routes as lr
    from src.auth_helpers import require_user
    app = FastAPI()
    app.include_router(lr.setup_label_routes())
    app.dependency_overrides[require_user] = lambda: user
    return TestClient(app)


# ── allow: a notice, once per chat and provider (`B2416`) ──────────────────

def test_first_cloud_send_requires_disclosure_once_per_provider(world):
    sid = _chat(world, "c1", ["health"])
    guard = _guard(world, sid)
    assert guard.reach == "notice" and guard.label_set == "health"
    with route_locality.guard_scope(guard):
        with pytest.raises(DisclosureRequired) as caught:
            route_locality.check_route(OPENAI)
        notice = caught.value.notice
        assert notice["provider"] == "api.openai.com" and notice["session_id"] == sid
        route_locality.check_route(LOCAL)       # this server: no notice
        # Fallbacks and side jobs pass over a provider nobody was told about.
        assert not route_locality.allowed(OPENAI) and route_locality.allowed(LOCAL)

    c = _client(world)
    r = c.post(f"/api/session/{sid}/disclosures", json={"url": OPENAI})
    assert r.status_code == 200, r.text
    assert r.json()["disclosure"]["provider"] == "api.openai.com"
    assert c.post(f"/api/session/{sid}/disclosures", json={"url": OPENAI}).status_code == 200

    guard = _guard(world, sid)
    with route_locality.guard_scope(guard):
        route_locality.check_route(OPENAI)
        route_locality.check_route(OPENAI + "/chat/completions")
        with pytest.raises(DisclosureRequired):
            route_locality.check_route(ANTHROPIC)   # another provider: its own notice

    # One answer per chat: another labeled chat is told again.
    other = _chat(world, "c2", ["health"])
    with route_locality.guard_scope(_guard(world, other)):
        with pytest.raises(DisclosureRequired):
            route_locality.check_route(OPENAI)

    acks = _audit("disclosure_ack")
    assert [(a["session_id"], a["detail"]["provider"]) for a in acks] == [(sid, "api.openai.com")]
    sends = _audit("cloud_send")
    assert [(s["session_id"], s["detail"]["provider"]) for s in sends] == [(sid, "api.openai.com")], \
        "one row per turn and provider, however many calls"
    assert all("blood" not in json.dumps(a) for a in acks + sends)


def test_disclosure_names_provider_and_baa_state(world):
    sid = _chat(world, "c3", ["legal"])
    _endpoint(world, OPENAI, baa=True)
    with route_locality.guard_scope(_guard(world, sid)):
        with pytest.raises(DisclosureRequired) as caught:
            route_locality.check_route(OPENAI)
    n = caught.value.notice
    assert n["provider_label"] and n["baa_on_file"] is True and n["url"] == OPENAI
    assert f"stored on {n['provider_label']}'s servers under its own retention policy" in n["sentence"]
    assert "An admin has a BAA with it on file." in n["sentence"]
    assert "notice above the message box" in caught.value.sentence

    c = _client(world)
    route = c.get(f"/api/session/{sid}/route").json()
    assert route["ok"] is False and route["locality"] == "cloud"
    assert route["notice"]["baa_on_file"] is True
    c.post(f"/api/session/{sid}/disclosures", json={"url": OPENAI})
    listed = c.get(f"/api/session/{sid}/disclosures").json()["disclosures"]
    assert [(d["provider"], d["baa_on_file"]) for d in listed] == [("api.openai.com", True)]
    assert c.get(f"/api/session/{sid}/route").json() == {"ok": True, "locality": "cloud"}
    assert c.get(f"/api/session/{sid}/route", params={"url": LOCAL}).json()["ok"] is True


def test_the_notice_is_only_for_its_owner_and_a_labeled_cloud_send(world):
    sid = _chat(world, "c4", ["health"])
    plain = _chat(world, "c5", None)
    c = _client(world)
    assert c.post(f"/api/session/{plain}/disclosures", json={"url": OPENAI}).status_code == 400
    assert c.post(f"/api/session/{sid}/disclosures", json={"url": LOCAL}).status_code == 400
    assert c.get(f"/api/session/{plain}/route").json() == {"ok": True, "locality": "cloud"}
    bob = _client(world, user="bob")
    assert bob.post(f"/api/session/{sid}/disclosures", json={"url": OPENAI}).status_code == 404
    assert bob.get(f"/api/session/{sid}/route").status_code == 404
    _set_cloud(world, "health", "local_only")
    r = c.post(f"/api/session/{sid}/disclosures", json={"url": OPENAI})
    assert r.status_code == 409 and "keeps to local models" in r.json()["detail"]
    assert _audit("disclosure_ack") == []


# ── local_only and baa_only, live (`B2417`, `B2418`) ───────────────────────

def test_local_only_label_refuses_cloud_everywhere(world):
    _set_cloud(world, "financial", "local_only")
    sid = _chat(world, "c6", ["health", "financial"])
    guard = _guard(world, sid)
    assert guard.local_only and "labeled Financial and Health" in guard.sentence
    from src import llm_core
    from src.embeddings import EmbeddingClient
    msgs = [{"role": "user", "content": "my diagnosis"}]
    with route_locality.guard_scope(guard):
        for call in (lambda: route_locality.check_route(OPENAI),
                     lambda: llm_core.llm_call(OPENAI, "m", msgs),
                     lambda: EmbeddingClient(url=OPENAI + "/embeddings", model="e").encode(["x"])):
            with pytest.raises(RouteRefused) as caught:
                call()
            assert not isinstance(caught.value, DisclosureRequired)
            assert caught.value.sentence == guard.sentence
        assert route_locality.refusal(ANTHROPIC) == guard.sentence
        route_locality.check_route(LOCAL)
    refused = _audit("local_only_refused")
    assert sorted(r["detail"]["provider"] for r in refused) == ["api.anthropic.com", "api.openai.com"]
    assert all(r["labels"] == ["financial", "health"] for r in refused)


def test_baa_only_label(world):
    _set_cloud(world, "health", "baa_only")
    sid = _chat(world, "c7", ["health"])
    _endpoint(world, OPENAI, baa=False)
    guard = _guard(world, sid)
    assert guard.reach == "baa_only"
    with route_locality.guard_scope(guard):
        with pytest.raises(RouteRefused) as caught:
            route_locality.check_route(OPENAI)
        assert "has no BAA on file" in caught.value.sentence
        assert "cloud endpoints with a BAA on file" in caught.value.sentence
    db = world.db()
    try:
        db.query(cdb.ModelEndpoint).update({"baa_on_file": True})
        db.commit()
    finally:
        db.close()
    with route_locality.guard_scope(_guard(world, sid)):
        route_locality.check_route(OPENAI)      # BAA on file: through, no notice
        with pytest.raises(RouteRefused):
            route_locality.check_route(ANTHROPIC)   # no endpoint, no BAA


def test_the_strictest_guard_holds_and_a_lost_label_keeps_to_local(world):
    from src.route_locality import RouteGuard
    sid = _chat(world, "c8", ["health"])
    notice = _guard(world, sid)
    pin = RouteGuard(local_only=True, sentence="pinned")
    assert notice.stricter(pin) is pin and pin.stricter(notice) is pin
    assert notice.stricter(None) is notice
    # A label the catalog no longer has never loosens the chat.
    db = world.db()
    try:
        db.query(cdb.SensitivityLabel).filter(cdb.SensitivityLabel.key == "health").delete()
        db.commit()
    finally:
        db.close()
    assert _guard(world, sid).local_only
    assert _guard(world, _chat(world, "c9", None)) is None


def test_the_chat_doors_refuse_before_the_message_is_kept(world):
    import routes.chat_routes as cr
    world.monkeypatch.setattr(cr, "SessionLocal", world.db)
    sid = _chat(world, "c10", ["health"])
    name, guard = cr._turn_route_guard("alice", sid)
    assert guard.reach == "notice"
    with pytest.raises(HTTPException) as caught:
        cr._refuse_for_route(guard, OPENAI)
    assert caught.value.status_code == 409
    assert caught.value.detail["reason"] == "cloud_notice"
    assert caught.value.detail["notice"]["provider"] == "api.openai.com"
    cr._refuse_for_route(guard, LOCAL)
    cr._refuse_for_route(None, OPENAI)
    _set_cloud(world, "health", "local_only")
    with pytest.raises(HTTPException) as caught:
        cr._refuse_for_route(_turn(cr, sid), OPENAI)
    assert "keeps to local models" in caught.value.detail
    # Both doors ask it before the context (and the message) is built.
    src = (ROOT / "routes/chat_routes.py").read_text()
    stream = src.split("async def chat_stream(", 1)[1]
    assert stream.index("_refuse_for_route, _route_guard, sess.endpoint_url") < stream.index(
        "ctx = await build_chat_context(")
    assert src.count("await asyncio.to_thread(_refuse_for_route, _route_guard, sess.endpoint_url)") == 3


def _turn(cr, sid):
    return cr._turn_route_guard("alice", sid)[1]


def test_a_refused_call_in_a_run_says_why(world):
    import asyncio

    from src import agent_runs
    src = (ROOT / "src/agent_runs.py").read_text()
    assert "except RouteRefused as e:" in src and '"refused": True' in src
    published = []
    world.monkeypatch.setattr(agent_runs, "_publish", lambda run, chunk: published.append(chunk))

    async def refused():
        raise DisclosureRequired("named first", {"provider": "api.openai.com"})
        yield  # pragma: no cover

    world.monkeypatch.setattr(agent_runs, "_schedule_evict", lambda *a, **k: None)
    run = agent_runs._Run()
    asyncio.run(agent_runs._drain("s", run, refused()))
    assert run.status == "error"
    assert any('"refused": true' in c and "named first" in c for c in published)
    notices = []
    for c in published:
        for line in c.splitlines():
            if line.startswith("data: "):
                try:
                    notices.append(json.loads(line[len("data: "):]).get("notice"))
                except (ValueError, AttributeError):
                    continue  # a heartbeat or plain-text chunk carries no notice
    assert {"provider": "api.openai.com"} in notices


# ── the provider badge (`B2420`) ───────────────────────────────────────────

def test_provider_badge_on_every_labeled_reply(world):
    from routes.chat_helpers import save_assistant_response
    world.monkeypatch.setattr(cdb, "update_session_last_accessed", lambda sid: None)

    def saved(guard, metrics):
        sess = types.SimpleNamespace(history=[], model="m", endpoint_url=OPENAI)
        sess.add_message = sess.history.append
        sm = types.SimpleNamespace(save_sessions=lambda: None)
        with route_locality.guard_scope(guard):
            save_assistant_response(sess, sm, "x", "an answer", metrics)
        return sess.history[-1].metadata

    sid = _chat(world, "c11", ["health"])
    labeled = _guard(world, sid)
    assert saved(labeled, {"locality": "local"})["locality"] == "local"
    assert saved(labeled, {})["locality"] == "cloud", "no route said: the chat's model"
    assert "locality" not in saved(None, {"locality": "cloud"}), "an unlabeled chat keeps none"

    # Every route the stream names carries it.
    from src.endpoint_resolver import resolve_route_descriptor
    assert resolve_route_descriptor("", "")["locality"] == "cloud"
    assert resolve_route_descriptor(LOCAL, "")["locality"] == "local"
    src = (ROOT / "routes/chat_routes.py").read_text()
    assert '"locality": _selected_route.get("locality")' in src
    assert src.count('_actual_route.get("locality")') >= 6
    # The page paints it live and on a reload.
    chat = (ROOT / "static/js/chat.js").read_text()
    assert "if (json.locality) holder._locality = json.locality;" in chat
    assert "sessionModule.paintReplyBadge(roleEl, opts.locality" in chat
    renderer = (ROOT / "static/js/chatRenderer.js").read_text()
    assert "paintReplyLocality(r, metadata.locality" in renderer


# ── the admin's BAA flag (`B2417`) ─────────────────────────────────────────

def test_baa_on_file_is_a_column_the_admin_sets(world, tmp_path):
    old = create_engine(f"sqlite:///{tmp_path / 'old.db'}", poolclass=NullPool)
    with old.begin() as conn:
        conn.execute(text("CREATE TABLE model_endpoints (id VARCHAR PRIMARY KEY, name VARCHAR, base_url VARCHAR)"))
        conn.execute(text("INSERT INTO model_endpoints VALUES ('e', 'Cloud', 'https://api.openai.com/v1')"))
    cdb._migrate_add_label_columns(old)
    assert "baa_on_file" in {c["name"] for c in inspect(old).get_columns("model_endpoints")}
    with old.begin() as conn:
        assert conn.execute(text("SELECT baa_on_file FROM model_endpoints")).scalar() in (0, False)

    from src.model_context import endpoint_baa_on_file
    assert endpoint_baa_on_file(OPENAI) is False
    _endpoint(world, OPENAI, baa=True)
    assert endpoint_baa_on_file(OPENAI + "/chat/completions") is True
    assert endpoint_baa_on_file(ANTHROPIC) is False

    routes_src = (ROOT / "routes/model_routes.py").read_text()
    baa_route = routes_src.split('@router.put("/model-endpoints/{ep_id}/baa")', 1)[1].split("@router.", 1)[0]
    assert "require_admin(request)" in baa_route and "require_operator" not in baa_route
    toggle = routes_src.split("async def toggle_model_endpoint(", 1)[1].split("@router.", 1)[0]
    assert "baa_on_file" not in toggle
    assert '"baa_on_file": bool(getattr(r, "baa_on_file", False))' in routes_src
    admin = (ROOT / "static/js/admin.js").read_text()
    assert "data-adm-ep-baa" in admin and "/baa`" in admin and "method: 'PUT'" in admin and "JSON.stringify({ baa_on_file: box.checked })" in admin


# ── the page, under node ────────────────────────────────────────────────────

_DOM = r"""
class El {
  constructor(tag) { this.tagName = tag.toUpperCase(); this.children = []; this.attrs = {};
    this.listeners = {}; this.className = ''; this._text = ''; this.title = ''; this.disabled = false;
    this.hidden = false; this.style = { props: {}, setProperty(k, v) { this.props[k] = v; } };
    const set = new Set(); this.classList = { set, add: (c) => set.add(c), remove: (c) => set.delete(c),
      contains: (c) => set.has(c), toggle: (c, on) => (on ? set.add(c) : set.delete(c)) }; }
  get textContent() { return this._text + this.children.map((c) => c.textContent || '').join(''); }
  set textContent(v) { this._text = String(v); this.children = []; }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  appendChild(c) { this.children.push(c); return c; }
  append(...cs) { for (const c of cs) this.children.push(c); }
  remove() { this.removed = true; }
  querySelector(sel) { const cls = sel.split('.').pop(); return this.children.find((c) => c.className.split(' ').includes(cls) && !c.removed) || null; }
  addEventListener(t, f) { (this.listeners[t] ||= []).push(f); }
  async click() { for (const f of this.listeners.click || []) await f({ stopPropagation() {} }); }
}
globalThis.window = { location: { origin: 'http://x' } };
globalThis.document = { createElement: (t) => new El(t) };
"""

_CASES = r"""
const m = await import(process.argv[2]);
const r = await import(process.argv[3]);
const out = {};
const host = document.createElement('section');
const notice = { provider: 'api.openai.com', provider_label: 'OpenAI', baa_on_file: false,
  url: 'https://api.openai.com/v1',
  sentence: "Messages you send here will be stored on OpenAI's servers under its own retention policy. No BAA with it is on file." };
let sent = null, switched = 0;
m.renderCloudNotice(host, notice, { info: { color_token: '--label-health' },
  onSend: async (n) => { sent = n.url; }, onSwitch: () => { switched += 1; } });
out.hidden = host.hidden;
out.title = host.children[0].textContent;
out.text = host.children[1].textContent;
const buttons = host.children[2].children;
out.buttons = buttons.map((b) => [b.textContent, b.className]);
await buttons[1].click();
await buttons[0].click();
out.sent = sent; out.switched = switched;
out.color = host.style.props['--chat-label-color'];
m.renderCloudNotice(host, null);
out.cleared = host.hidden && host.children.length === 0;
const role = document.createElement('div');
r.paintReplyLocality(role, 'cloud', 'OpenRouter');
r.paintReplyLocality(role, 'cloud', 'OpenRouter');
out.badges = role.children.map((c) => [c.textContent, c.classList.contains('is-cloud')]);
r.paintReplyLocality(role, 'local');
out.local = role.children[0].textContent;
out.words = [r.localityText('local'), r.localityText('cloud'), r.localityText('cloud', 'X'), r.localityText('')];
console.log(JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_cloud_notice_and_the_badge_on_the_page(tmp_path):
    (tmp_path / "dom.mjs").write_text(_DOM)
    (tmp_path / "toolWindowZOrder.js").write_text("export function topPortalZ() { return 10001; }\n")
    labels = tmp_path / "chatLabels.mjs"
    labels.write_text("import './dom.mjs';\n" + (ROOT / "static/js/chatLabels.js").read_text())
    renderer_src = (ROOT / "static/js/chatRenderer.js").read_text()
    badge = re.search(r"/\*\* The badge's words.*?(?=export function replyModelPair)", renderer_src, re.S)
    assert badge, "the badge lives in chatRenderer.js"
    renderer = tmp_path / "badge.mjs"
    renderer.write_text("import './dom.mjs';\n" + badge.group(0))
    runner = tmp_path / "run.mjs"
    runner.write_text(_CASES)
    done = subprocess.run(["node", str(runner), labels.as_uri(), renderer.as_uri()],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["hidden"] is False
    assert out["title"] == "Before this chat goes to OpenAI"
    assert "under its own retention policy" in out["text"] and "No BAA" in out["text"]
    assert out["buttons"] == [["Switch to a local model", "chat-label-action"],
                              ["Send to OpenAI", "chat-label-action is-primary"]]
    assert out["sent"] == "https://api.openai.com/v1" and out["switched"] == 1
    assert out["color"] == "var(--label-health, var(--accent, var(--red)))"
    assert out["cleared"] is True
    assert out["badges"] == [["Cloud · OpenRouter", True]], "one badge, refreshed in place"
    assert out["local"] == "Local"
    assert out["words"] == ["Local", "Cloud", "Cloud · X", ""]


def test_the_composer_asks_before_a_labeled_message_leaves():
    chat = (ROOT / "static/js/chat.js").read_text()
    hold = chat.index("sessionModule.labeledRouteHold(sessionModule.getCurrentSessionId()")
    assert hold < chat.index("const res = await fetch(`${API_BASE}/api/chat_stream`")
    assert hold < chat.index("messageInput.value = ''") if "messageInput.value = ''" in chat else True
    sessions = (ROOT / "static/js/sessions.js").read_text()
    body = sessions.split("export async function labeledRouteHold(", 1)[1].split("\n}\n", 1)[0]
    assert "checkRoute(sessionId)" in body and "sendToProvider(sessionId, notice.url)" in body
    assert "getElementById('model-picker-btn')" in body
    html = (ROOT / "static/index.html").read_text()
    assert html.index('id="cloud-notice"') < html.index('<div class="chat-input-bar">')
