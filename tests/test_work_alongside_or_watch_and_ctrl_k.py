# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P15 (`B2335`) — work alongside the agent or watch it, and Ctrl+K.

The plan's tests, driven against a real workstation, a real SQLite file of
model endpoints and the real editor bundle:

  * in Alongside, an agent's edit is pending and the person's typing survives;
  * in Watch, the editor opens the file the agent writes, and goes where it is
    writing; any keystroke in the editor stops following;
  * a Ctrl+K change stays pending until it is accepted, and a Deny's reason
    goes back to the model, which writes those lines again;
  * Ctrl+K only ever reaches the person's own model, and a paid one counts
    against the person's daily allowance while a local one never does.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import pathlib
import shutil
import subprocess
from typing import Any, Dict, List

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = pathlib.Path(__file__).resolve().parents[1]

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
    "bob": {"admin": False, "privs": {"can_use_workstation": False}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return bool(_USERS.get(username, {}).get("admin"))

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture(autouse=True)
def _fresh():
    from src import code_live, code_pending
    code_live._reset_for_tests()
    code_pending._reset_for_tests()
    yield
    code_live._reset_for_tests()
    code_pending._reset_for_tests()


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import routes.code_routes as code_routes
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        with TestClient(app) as client:
            yield type("Code", (), {"client": client, "ws": ws})
    code_routes._vetted.clear()


def _station(who: str):
    from src.workstation_access import workstation_for
    return workstation_for(who, auth_manager=_Auth())


def _project(who: str, files: Dict[str, str]) -> str:
    from src.agent_tools.workstation_tools import _home_path
    client, account = _station(who)

    async def make():
        home = await _home_path(client, account)
        root = f"{home}/projects/p15"
        await client.write(account, f"{root}/.keep", b"", make_dirs=True)
        for rel, text in files.items():
            await client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True)
        return root
    return asyncio.run(make())


def _read(who: str, root: str, rel: str) -> str:
    client, account = _station(who)

    async def go():
        return (await client.read(account, f"{root}/{rel}"))["data"].decode()
    return asyncio.run(go())


def _write(who: str, root: str, rel: str, text: str) -> None:
    client, account = _station(who)
    asyncio.run(client.write(account, f"{root}/{rel}", text.encode(), make_dirs=True))


def _as(who):
    return {"x-test-user": who} if who else {}


def _agent_edit(root: str, old: str, new: str, path: str = "app.py", owner: str = "ann"):
    from src.agent_tools.workstation_tools import run_in_workstation
    _desc, result = asyncio.run(run_in_workstation(
        "edit_file", json.dumps({"path": path, "old_string": old, "new_string": new}),
        owner=owner, session_id="chat-1", workspace=root))
    assert not result.get("error"), result
    return result


def _pending(c, who, root):
    got = c.get("/api/code/pending", params={"project": root}, headers=_as(who))
    assert got.status_code == 200, got.text
    return got.json()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


APP = "def f():\n    return 1\n\n\ndef g():\n    return 'g'\n"


@pytest.fixture
def models(code, monkeypatch, tmp_path):
    """Ann's local model, Ann's paid one, and Cal's: a real SQLite file, and
    the model's far end replaced by a script that records what it was sent."""
    import core.database as cdb
    import src.endpoint_resolver as er
    from src import code_assist as CA
    from tests.helpers.walker_harness import make_db

    factory = make_db(monkeypatch, tmp_path / "models.db")
    monkeypatch.setattr(er, "resolve_url", lambda url: url)
    db = factory()
    db.add(cdb.ModelEndpoint(id="ann-local", name="Ann's box", is_enabled=True, owner="ann",
                             base_url="http://127.0.0.1:1234/v1", endpoint_kind="local",
                             cached_models='["coder"]'))
    db.add(cdb.ModelEndpoint(id="ann-paid", name="Ann's API", is_enabled=True, owner="ann",
                             base_url="https://api.openai.com/v1", endpoint_kind="cloud",
                             api_key="sk-ann", cached_models='["gpt-x"]'))
    db.add(cdb.ModelEndpoint(id="cal-paid", name="Cal's API", is_enabled=True, owner="cal",
                             base_url="https://api.openai.com/v1", endpoint_kind="cloud",
                             api_key="sk-cal", cached_models='["gpt-x"]'))
    db.commit()
    db.close()
    usage = tmp_path / "usage.json"
    monkeypatch.setattr(CA, "_usage_path", lambda: str(usage))
    sent: List[Dict[str, Any]] = []
    answers: List[str] = []

    async def fake(url, model, headers, messages, *, max_tokens, timeout):
        sent.append({"url": url, "model": model, "headers": headers, "messages": messages})
        return answers.pop(0) if answers else "```python\n    return 42\n```"
    monkeypatch.setattr(CA, "_call", fake)
    return type("Models", (), {"sent": sent, "answers": answers, "usage": usage})


def _inline(c, who, root, endpoint="ann-local", model="coder", **extra):
    body = {"project": root, "path": "app.py", "endpoint_id": endpoint, "model": model,
            "ask": "return 42 instead", "text": "    return 1", "before": "def f():\n", "after": "\n\n\ndef g():\n"}
    body.update(extra)
    return c.post("/api/code/inline", headers=_as(who), json=body)


# ── Ctrl+K on the server ─────────────────────────────────────────────────────

def test_ctrl_k_asks_the_persons_own_model_and_writes_nothing(code, models):
    root = _project("ann", {"app.py": APP})
    c = code.client
    got = _inline(c, "ann", root)
    assert got.status_code == 200, got.text
    assert got.json()["text"] == "    return 42"           # the fence a chat model adds is gone
    assert got.json()["model"] == "coder" and got.json()["charged"] == 0
    [call] = models.sent
    assert call["url"].startswith("http://127.0.0.1:1234/")
    prompt = call["messages"][-1]["content"]
    assert "File: app.py" in prompt and "    return 1" in prompt and "Request: return 42 instead" in prompt
    # Nothing is written: the editor puts the text in as a pending change.
    assert _read("ann", root, "app.py") == APP
    # Another person's model is not Ann's to use, and nobody else reaches Ann's project.
    assert _inline(c, "ann", root, endpoint="cal-paid", model="gpt-x").status_code == 404
    for who in ("cal", "bob", None):
        assert _inline(c, who, root, endpoint="cal-paid", model="gpt-x").status_code in (400, 401, 403, 404)
    assert len(models.sent) == 1
    # Ask for something, always.
    assert _inline(c, "ann", root, ask="  ").status_code == 400


def test_a_ctrl_k_change_stays_pending_until_it_is_accepted(code, models):
    root = _project("ann", {"app.py": APP})
    c = code.client
    text = _inline(c, "ann", root).json()["text"]
    # The editor puts it in and the file is written; then it joins the list over the file as it was.
    _write("ann", root, "app.py", APP.replace("    return 1", text))
    got = c.post("/api/code/pending/inline", headers=_as("ann"),
                 json={"project": root, "path": "app.py", "base": APP, "model": "coder"})
    assert got.status_code == 200, got.text
    [f] = _pending(c, "ann", root)["files"]
    assert f["base"] == APP and f["by"] == ["coder (Ctrl+K)"] and f["agents"] == ["inline:coder"]
    # Accepting it is the person's word; until then it waits.
    c.post("/api/code/pending/accept", headers=_as("ann"), json={"project": root, "paths": ["app.py"]})
    assert _pending(c, "ann", root)["files"] == []
    assert "return 42" in _read("ann", root, "app.py")
    # A Ctrl+K edit over an agent's pending change keeps the agent's base.
    from src.agent_tools.workstation_tools import run_in_workstation
    asyncio.run(run_in_workstation("edit_file", json.dumps({"path": "app.py", "old_string": "return 'g'",
                                                           "new_string": "return 'G'"}),
                                   owner="ann", session_id="chat-1", workspace=root))
    [f] = _pending(c, "ann", root)["files"]
    agent_base = f["base"]
    c.post("/api/code/pending/inline", headers=_as("ann"),
           json={"project": root, "path": "app.py", "base": "anything else", "model": "coder"})
    [f] = _pending(c, "ann", root)["files"]
    assert f["base"] == agent_base and f["agents"] == ["chat", "inline:coder"]
    # Nobody else can put a change on Ann's list.
    for who in ("cal", "bob", None):
        bad = c.post("/api/code/pending/inline", headers=_as(who),
                     json={"project": root, "path": "app.py", "base": "x", "model": "m"})
        assert bad.status_code in (400, 401, 403, 404)


def test_a_denied_ctrl_k_change_goes_back_to_the_model_with_the_reason(code, models):
    root = _project("ann", {"app.py": APP})
    c = code.client
    models.answers.append("    return 1 + 41")
    got = _inline(c, "ann", root, text="    return 1\n", denied="    return 42\n",
                  reason="Keep the 1 so the diff reads as a change of it")
    assert got.status_code == 200 and got.json()["text"] == "    return 1 + 41"
    prompt = models.sent[-1]["messages"][-1]["content"]
    assert "Your last version of the part was denied" in prompt
    assert "    return 42" in prompt and "Keep the 1 so the diff" in prompt
    # The deny is recorded against the Ctrl+K writer, by its name.
    _write("ann", root, "app.py", APP.replace("return 1", "return 42"))
    c.post("/api/code/pending/inline", headers=_as("ann"),
           json={"project": root, "path": "app.py", "base": APP, "model": "coder"})
    d = c.post("/api/code/pending/deny", headers=_as("ann"), json={
        "project": root, "path": "app.py", "reason": "Keep the 1", "lines": {"from": 2, "to": 2},
        "removed": "    return 1\n", "agent": "inline:coder"})
    assert d.status_code == 200 and d.json()["message"].startswith("coder (Ctrl+K): I denied your change")
    assert _read("ann", root, "app.py") == APP.replace("return 1", "return 42")   # a deny removes nothing


def test_a_paid_model_counts_against_the_persons_allowance_and_a_local_one_never(code, models, monkeypatch):
    from src import code_assist as CA
    root = _project("ann", {"app.py": APP})
    c = code.client
    monkeypatch.setattr(CA, "admin_cap", lambda: 400)
    got = _inline(c, "ann", root, endpoint="ann-paid", model="gpt-x")
    assert got.status_code == 200, got.text
    charged = got.json()["charged"]
    assert charged > 0 and CA.spent_today("ann") == charged
    assert models.sent[-1]["headers"].get("Authorization") == "Bearer sk-ann"   # Ann's key, never Cal's
    assert CA.spent_today("cal") == 0
    # Spend up to the allowance: the next paid call is refused, before the model is asked.
    while CA.spent_today("ann") < 400:
        assert _inline(c, "ann", root, endpoint="ann-paid", model="gpt-x").status_code == 200
    n = len(models.sent)
    over = _inline(c, "ann", root, endpoint="ann-paid", model="gpt-x")
    assert over.status_code == 429 and "today's 400 tokens on paid models" in over.json()["detail"]
    assert len(models.sent) == n
    # A local model has no cap and is never counted.
    local = _inline(c, "ann", root)
    assert local.status_code == 200 and local.json()["charged"] == 0
    # No cap at all: 0.
    monkeypatch.setattr(CA, "admin_cap", lambda: 0)
    assert _inline(c, "ann", root, endpoint="ann-paid", model="gpt-x").status_code == 200


def test_the_way_of_working_is_one_of_the_editors_settings():
    from routes.code_routes import DEFAULT_SETTINGS, checked_settings
    assert DEFAULT_SETTINGS["follow_mode"] == "alongside"
    assert checked_settings({"follow_mode": "watch"})["follow_mode"] == "watch"
    with pytest.raises(ValueError):
        checked_settings({"follow_mode": "drive"})
    ed = (ROOT / "static" / "js" / "codeEditor.js").read_text(encoding="utf-8")
    assert "follow_mode: 'alongside'" in ed


# ── the editor: the real CodeMirror bundle and the modules as shipped ────────

_EDITOR = r"""
import * as cm from './cm.js';
import * as PD from './codePending.js';
import * as IN from './codeInline.js';
import { createFollow, takesOver } from './codeFollow.js';
import { writeFileSync } from 'node:fs';
const out = {};
const base = 'a\nb\nc\nd\ne\n';
let state = cm.state.EditorState.create({
  doc: base,
  extensions: [cm.commands.history(), PD.kit(cm).comp.of(PD.mergeExtension(cm, base, {
    controls: false, keys: { accept: () => true, deny: () => true } }))],
});
const orig = () => cm.merge.getOriginalDoc(state).toString();
// Alongside: the agent's change arrives (not typed by the person): pending.
state = state.update({ changes: { from: state.doc.line(2).from, to: state.doc.line(2).to, insert: 'AGENT' },
  annotations: [PD.kit(cm).notTyped.of(true), cm.state.Transaction.remote.of(true)] }).state;
out.agent = { count: PD.count(cm, state), base: orig() };
// The person types on line 5 meanwhile: their text stays, and is theirs.
state = state.update({ changes: { from: state.doc.line(5).to, insert: ' mine' }, userEvent: 'input.type' }).state;
out.typed = { count: PD.count(cm, state), base: orig(), doc: state.doc.toString() };
// Ctrl+K on line 4: picked as whole lines, the model's text put in as not typed.
state = state.update({ selection: { anchor: state.doc.line(4).from + 0, head: state.doc.line(4).to } }).state;
const range = IN.pickRange(state);
out.range = [range.from, range.to, range.empty];
out.ctx = IN.context(state, range);
state = state.update(IN.applySpec(cm, IN.findAgain(state, range, out.ctx.text), 'D4')).state;
out.ctrlK = { count: PD.count(cm, state), base: orig(), doc: state.doc.toString() };
// It stays pending until accepted.
const ch = PD.chunkAt(cm, state, state.doc.line(4).from);
state = state.update(PD.acceptSpec(cm, state, ch)).state;
out.accepted = { count: PD.count(cm, state), base: orig() };
// A selection that ends at the start of a line does not take that line.
let s2 = cm.state.EditorState.create({ doc: 'x\ny\nz\n', selection: { anchor: 0, head: 4 } });
out.wide = IN.pickRange(s2);
s2 = cm.state.EditorState.create({ doc: 'x\ny\nz\n', selection: { anchor: 3 } });
out.cursor = IN.pickRange(s2);
// The lines moved while the model worked: found again; changed: refused.
const moved = cm.state.EditorState.create({ doc: 'new top\nx\ny\nz\n' });
out.found = IN.findAgain(moved, { from: 0, to: 3 }, 'x\ny');
out.lost = IN.findAgain(moved, { from: 0, to: 3 }, 'gone');

// Watch: the follower, over a fake window.
let t = 0;
const opened = [];
const revealed = [];
let current = 'a.py';
const f = createFollow({
  open: async (p) => { opened.push(p); current = p; },
  reveal: (p, pos) => revealed.push([p, pos]),
  current: () => current,
  status: () => {},
  now: () => t,
});
out.alongside = await f.agentWrote('b.py', 3);
f.setMode('watch');
t = 10000;
out.watch = await f.agentWrote('b.py', 7);
out.sameFile = await f.agentWrote('b.py', 12);
t = 10100;
out.tooSoon = await f.agentWrote('c.py', 1);       // a burst across files stays on the first
t = 20000;
out.presence = await f.presence({ writing: { 'c.py': 'Gemma' } });
out.peers = await f.peersMoved('c.py', [{ kind: 'person', sel: { head: 1 } }, { kind: 'agent', sel: { head: 40, anchor: 40 } }]);
out.keys = {
  letter: takesOver({ key: 'a' }), enter: takesOver({ key: 'Enter' }), paste: takesOver({ key: 'v', ctrlKey: true }),
  arrow: takesOver({ key: 'ArrowDown' }), copy: takesOver({ key: 'c', ctrlKey: true }),
  chord: takesOver({ key: 'f', ctrlKey: true, altKey: true }), shift: takesOver({ key: 'Shift', shiftKey: true }),
};
out.typedStops = f.typed();
t = 30000;
out.afterTyping = await f.agentWrote('d.py', 1);
f.resume();
out.resumed = await f.agentWrote('d.py', 2);
out.opened = opened;
out.revealed = revealed;
f.setMode('alongside');
out.backAlongside = await f.agentWrote('e.py', 1);
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_alongside_keeps_typing_and_watch_follows_until_a_keystroke(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    for name in ("codePending.js", "codeInline.js", "codeFollow.js"):
        shutil.copy(ROOT / "static" / "js" / name, tmp_path / name)
    (tmp_path / "run.mjs").write_text(_EDITOR, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    # Alongside: the agent's change is pending; the person's typing survives and is theirs.
    assert out["agent"] == {"count": 1, "base": "a\nb\nc\nd\ne\n"}
    assert out["typed"]["count"] == 1 and out["typed"]["base"] == "a\nb\nc\nd\ne mine\n"
    assert "e mine" in out["typed"]["doc"] and "AGENT" in out["typed"]["doc"]
    # Ctrl+K: whole lines, the file around them, and a change that waits.
    assert out["range"][2] is False and out["ctx"]["text"] == "d"
    assert out["ctx"]["before"].endswith("c\n") and out["ctx"]["after"].startswith("\ne mine")
    assert out["ctrlK"]["count"] == 2 and "D4" in out["ctrlK"]["doc"] and "D4" not in out["ctrlK"]["base"]
    assert out["accepted"]["count"] == 1 and "D4" in out["accepted"]["base"]
    assert out["wide"] == {"from": 0, "to": 3, "empty": False}
    assert out["cursor"] == {"from": 3, "to": 3, "empty": True}
    assert out["found"] == {"from": 8, "to": 11} and out["lost"] is None
    # Watch: the file the agent writes opens, and the view goes where it writes.
    assert out["alongside"] is False
    assert out["watch"] is True and out["sameFile"] is True and out["tooSoon"] is False
    assert out["presence"] is True and out["peers"] is True
    assert out["opened"][:2] == ["b.py", "c.py"]
    assert ["b.py", 7] in out["revealed"] and ["b.py", 12] in out["revealed"] and ["c.py", 40] in out["revealed"]
    # Typing stops following; asking again picks it up; Alongside never moves the editor.
    assert out["keys"] == {"letter": True, "enter": True, "paste": True, "arrow": False, "copy": False,
                           "chord": False, "shift": False}
    assert out["typedStops"] is True and out["afterTyping"] is False
    assert out["resumed"] is True and out["opened"][-1] == "d.py"
    assert out["backAlongside"] is False and "e.py" not in out["opened"]


# ── wiring: the window and the routes ─────────────────────────────────────────

def test_the_window_wires_the_switch_ctrl_k_and_following():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    for needle in ("import { createFollow, takesOver } from './codeFollow.js';",
                   "import * as IN from './codeInline.js';",
                   "{ key: 'Mod-k', run: (view) => { _inlineAt(doc, view); return true; } }",
                   "e.target.closest('.cm-editor') && takesOver(e)) _follow.typed();",
                   "if (_follow && at >= 0) _follow.agentWrote(doc.path, at);",
                   "if (_follow) _follow.peersMoved(doc.path, peers);",
                   "if (_follow) _follow.presence(got);",
                   "'/api/code/inline'", "'/api/code/pending/inline'",
                   "if (agent.startsWith(INLINE_BY)) { await _inlineRevise(",
                   "cde-mode-btn", "['Follow the agent again', 'Ctrl+Alt+F'"):
        assert needle in src, needle
    # A Ctrl+K change is never the person's typing, in either group.
    assert "if (u.transactions.some((tr) => tr.annotation(PD.kit(_cm).notTyped))) ann.push(PD.kit(_cm).notTyped.of(true));" in src
    inline = (ROOT / "static" / "js" / "codeInline.js").read_text(encoding="utf-8")
    assert "annotations: [kit(cm).notTyped.of(true)]" in inline
    chat = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
    assert "model: () => _route()," in chat
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    assert '@router.post("/inline")' in routes and '@router.post("/pending/inline")' in routes
    assistant = (ROOT / "src" / "code_assist.py").read_text(encoding="utf-8")
    assert "owner_filter(q, ModelEndpoint, owner)" in assistant
