# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P16 (`B2336`) — Tab completions from the person's own model.

The plan's tests:

  * ghost text shows only after a pause, and only with a model picked;
  * Tab puts it in; typing past it drops it;
  * a paid model's cost counts against the person's budget;
  * another person's files never enter the context: only what the person's own
    editor sends (the text around their cursor in their own project) is used,
    with their own model or a shared default the admin picked.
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
        root = f"{home}/projects/p16"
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
    db.add(cdb.ModelEndpoint(id="shared-box", name="The office box", is_enabled=True, owner=None,
                             base_url="http://127.0.0.1:5678/v1", endpoint_kind="local",
                             cached_models='["fim-coder"]'))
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
    fims: List[Dict[str, Any]] = []
    refuse: List[str] = []

    async def fake_fim(url, model, headers, prefix, suffix, *, max_tokens, timeout):
        fims.append({"url": url, "model": model, "headers": headers, "prefix": prefix, "suffix": suffix})
        if any(url.startswith(r) for r in refuse):
            raise CA.FimRefused("404")
        return "1 + 41"
    monkeypatch.setattr(CA, "_fim_call", fake_fim)
    monkeypatch.setattr(CA, "_CHAT_ONLY", {})
    monkeypatch.setattr(CA, "default_pick", lambda: ("", ""))
    return type("Models", (), {"sent": sent, "answers": answers, "usage": usage, "fims": fims,
                               "refuse": refuse})


def _complete(c, who, root, pick="ann-local|coder", **extra):
    body = {"project": root, "path": "app.py", "pick": pick,
            "prefix": "def f():\n    return ", "suffix": "\n\n\ndef g():\n    return 'g'\n"}
    body.update(extra)
    return c.post("/api/code/complete", headers=_as(who), json=body)


# ── the server ───────────────────────────────────────────────────────────────

def test_a_completion_uses_the_persons_own_model_and_only_what_their_editor_sent(code, models):
    root = _project("ann", {"app.py": APP, "secret.py": "TOKEN = 'ann-only'\n"})
    c = code.client
    got = _complete(c, "ann", root)
    assert got.status_code == 200, got.text
    assert got.json() == {"text": "1 + 41", "model": "coder", "charged": 0}
    [call] = models.fims
    # Fill-in-the-middle on the endpoint's own /completions, with a suffix.
    assert call["url"] == "http://127.0.0.1:1234/v1/completions"
    assert call["prefix"] == "def f():\n    return " and call["suffix"].startswith("\n\n\ndef g()")
    # Nothing is read from the workstation: no other file is in it.
    assert "ann-only" not in json.dumps(models.fims) + json.dumps(models.sent)
    # Another person's model is not Ann's, and nobody else reaches Ann's project.
    assert _complete(c, "ann", root, pick="cal-paid|gpt-x").status_code == 404
    for who in ("cal", "bob", None):
        assert _complete(c, who, root, pick="cal-paid|gpt-x").status_code in (400, 401, 403, 404)
    assert len(models.fims) == 1
    # A path outside the project is refused, like every file route.
    assert _complete(c, "ann", root, path="../../etc/passwd").status_code in (400, 403, 404)


def test_completions_are_off_until_a_model_is_picked_and_the_admin_default_is_shared(code, models, monkeypatch):
    from src import code_assist as CA
    root = _project("ann", {"app.py": APP})
    c = code.client
    off = _complete(c, "ann", root, pick="")
    assert off.status_code == 409 and "Tab completions are off" in off.json()["detail"]
    assert models.fims == [] and models.sent == []
    # The admin's default is used by anyone with no pick of their own.
    monkeypatch.setattr(CA, "default_pick", lambda: ("shared-box", "fim-coder"))
    got = _complete(c, "ann", root, pick="")
    assert got.status_code == 200 and got.json()["model"] == "fim-coder"
    assert models.fims[-1]["url"] == "http://127.0.0.1:5678/v1/completions"
    # The person's own pick wins over the default.
    assert _complete(c, "ann", root).json()["model"] == "coder"
    # The default must be a shared endpoint: one person's own is refused.
    assert CA.checked_default("shared-box|fim-coder") == "shared-box|fim-coder"
    assert CA.checked_default("") == ""
    for bad in ("ann-local|coder", "cal-paid|gpt-x", "nowhere|m", "no-bar", 7):
        with pytest.raises(ValueError):
            CA.checked_default(bad)
    routes = (ROOT / "routes" / "auth_routes.py").read_text(encoding="utf-8")
    assert 'if key == "code_complete_default":' in routes and "to_thread(checked_default, val)" in routes
    from src.settings import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["code_complete_default"] == ""


def test_an_endpoint_without_fill_in_the_middle_is_asked_through_chat(code, models):
    from src import code_assist as CA
    root = _project("ann", {"app.py": APP})
    c = code.client
    models.refuse.append("http://127.0.0.1:1234/")
    models.answers.append("```python\n1 + 41\n```")
    got = _complete(c, "ann", root)
    assert got.status_code == 200 and got.json()["text"] == "1 + 41"
    prompt = models.sent[-1]["messages"][-1]["content"]
    assert "Before the cursor:" in prompt and "def f():\n    return " in prompt
    # Remembered: the next one goes straight to chat.
    n = len(models.fims)
    models.answers.append("1 + 41")
    assert _complete(c, "ann", root).status_code == 200
    assert len(models.fims) == n and len(models.sent) == 2
    # The text after the cursor is never repeated in the ghost.
    assert CA.trim_ghost("x = 1)", ")\nnext") == "x = 1"


def test_a_paid_models_completions_count_against_the_persons_allowance(code, models, monkeypatch):
    from src import code_assist as CA
    root = _project("ann", {"app.py": APP})
    c = code.client
    monkeypatch.setattr(CA, "admin_cap", lambda: 60)
    got = _complete(c, "ann", root, pick="ann-paid|gpt-x")
    assert got.status_code == 200 and got.json()["charged"] > 0
    assert models.fims[-1]["headers"].get("Authorization") == "Bearer sk-ann"
    assert CA.spent_today("ann") == got.json()["charged"] and CA.spent_today("cal") == 0
    while CA.spent_today("ann") < 60:
        assert _complete(c, "ann", root, pick="ann-paid|gpt-x").status_code == 200
    n = len(models.fims)
    over = _complete(c, "ann", root, pick="ann-paid|gpt-x")
    assert over.status_code == 429 and len(models.fims) == n
    # Local models are never counted, so completions go on.
    local = _complete(c, "ann", root)
    assert local.status_code == 200 and local.json()["charged"] == 0
    # The editor's settings show the allowance.
    info = c.get("/api/code/complete/info", headers=_as("ann")).json()
    assert info["cap"] == 60 and info["spent_today"] >= 60 and info["default"] == ""
    assert c.get("/api/code/complete/info", headers=_as("cal")).json()["spent_today"] == 0


def test_the_completion_settings_are_the_editors():
    from routes.code_routes import DEFAULT_SETTINGS, checked_settings
    assert DEFAULT_SETTINGS["tab_complete"] is True and DEFAULT_SETTINGS["complete_model"] == ""
    assert DEFAULT_SETTINGS["complete_delay"] == 400
    ok = checked_settings({"tab_complete": False, "complete_model": "ann-local|coder", "complete_delay": 900})
    assert ok["tab_complete"] is False and ok["complete_model"] == "ann-local|coder"
    for bad in ({"complete_model": "no-bar"}, {"complete_model": 3}, {"complete_delay": 10},
                {"complete_delay": 99999}, {"tab_complete": "yes"}):
        with pytest.raises(ValueError):
            checked_settings(bad)
    ed = (ROOT / "static" / "js" / "codeEditor.js").read_text(encoding="utf-8")
    assert "tab_complete: true, complete_model: '', complete_delay: 400," in ed
    # Every number the editor keeps is held to the server's range, not another's.
    from routes.code_routes import SETTING_NUMBERS
    for key, (low, high) in SETTING_NUMBERS.items():
        assert f"{key}: [{low}, {high}]" in ed, key


# ── the editor: the real CodeMirror bundle and the module as shipped ─────────

_EDITOR = r"""
import * as cm from './cm.js';
import * as CC from './codeComplete.js';
import { writeFileSync } from 'node:fs';
const out = {};
const k = CC.kit(cm);
let state = cm.state.EditorState.create({ doc: 'def f():\n    return \n', selection: { anchor: 20 },
  extensions: [k.extension] });
const show = (st, pos, text) => st.update({ effects: k.setGhost.of({ pos, text }) }).state;
// Tab puts the ghost in, as the person's own typing.
state = show(state, 20, '1 + 41');
out.ghost = CC.ghostAt(cm, state);
const spec = CC.acceptSpec(cm, state);
out.event = spec.userEvent;
let tabbed = state.update(spec).state;
out.tabbed = { doc: tabbed.doc.toString(), head: tabbed.selection.main.head, ghost: CC.ghostAt(cm, tabbed) };
// Typing its own next characters walks through it.
let walk = state.update({ changes: { from: 20, insert: '1 ' }, selection: { anchor: 22 }, userEvent: 'input.type' }).state;
out.walked = CC.ghostAt(cm, walk);
// Typing anything else drops it.
let diverge = state.update({ changes: { from: 20, insert: 'x' }, selection: { anchor: 21 }, userEvent: 'input.type' }).state;
out.diverged = CC.ghostAt(cm, diverge);
// Typing past its end drops it.
let past = state.update({ changes: { from: 20, insert: '1 + 41;' }, selection: { anchor: 27 }, userEvent: 'input.type' }).state;
out.past = CC.ghostAt(cm, past);
// Moving the cursor drops it, and Tab then does what it always did.
let moved = state.update({ selection: { anchor: 3 } }).state;
out.moved = CC.ghostAt(cm, moved);
out.noTab = CC.acceptSpec(cm, moved);
// An agent's change (not the person's typing) is not a reason to ask.
const remote = state.update({ changes: { from: 0, insert: '#\n' }, annotations: [cm.state.Transaction.remote.of(true)] });
const typed = state.update({ changes: { from: 20, insert: '1' }, userEvent: 'input.type' });
const tabTr = state.update(spec);
out.whoTyped = [CC.typedByPerson(remote), CC.typedByPerson(typed), CC.typedByPerson(tabTr)];
out.ctx = CC.contextAt(state, 20);

// The scheduler: only after a pause, only with a model picked.
const timers = [];
let enabled = false;
const asked = [];
const shown = [];
const sched = CC.createScheduler({
  enabled: () => enabled,
  delay: () => 400,
  ask: async (ctx) => { asked.push(ctx); return 'GHOST'; },
  show: (pos, text) => shown.push([pos, text]),
  setTimeout: (f, ms) => { timers.push({ f, ms, live: true }); return timers.length - 1; },
  clearTimeout: (i) => { timers[i].live = false; },
});
out.offSchedules = sched.typed(state);
out.offTimers = timers.length;
enabled = true;
out.onSchedules = sched.typed(state);
out.delay = timers[timers.length - 1].ms;
out.askedBeforePause = asked.length;
// Typing again before the pause restarts it: the first one never asks.
sched.typed(state);
out.firstLive = timers[0 + out.offTimers].live;
for (const t of timers) if (t.live) await t.f();
out.askedAfterPause = asked.length;
out.shown = shown;
// A move after asking and before the answer: nothing is shown.
let release;
const slow = CC.createScheduler({
  enabled: () => true, delay: () => 0,
  ask: () => new Promise((r) => { release = r; }),
  show: (pos, text) => shown.push(['late', pos, text]),
  setTimeout: (f) => { setTimeout(f, 0); return 1; }, clearTimeout: () => {},
});
slow.typed(state);
await new Promise((r) => setTimeout(r, 5));
slow.cancel();
release('LATE');
await new Promise((r) => setTimeout(r, 5));
out.lateShown = shown.some((s) => s[0] === 'late');
// Nothing before the cursor: nothing to complete.
out.emptyDoc = sched.typed(cm.state.EditorState.create({ doc: '   ' }));
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_ghost_text_shows_after_a_pause_tab_puts_it_in_and_typing_past_it_drops_it(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codeComplete.js", tmp_path / "codeComplete.js")
    (tmp_path / "run.mjs").write_text(_EDITOR, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["ghost"] == {"pos": 20, "text": "1 + 41"}
    assert out["event"] == "input.complete"
    assert out["tabbed"] == {"doc": "def f():\n    return 1 + 41\n", "head": 26, "ghost": None}
    assert out["walked"] == {"pos": 22, "text": "+ 41"}
    assert out["diverged"] is None and out["past"] is None and out["moved"] is None and out["noTab"] is None
    assert out["whoTyped"] == [False, True, False]
    assert out["ctx"] == {"prefix": "def f():\n    return ", "suffix": "\n"}
    # Off with no model: nothing scheduled, nothing asked.
    assert out["offSchedules"] is False and out["offTimers"] == 0
    # With one: asked only once the typing pauses, and only for the last pause.
    assert out["onSchedules"] is True and out["delay"] == 400
    assert out["askedBeforePause"] == 0 and out["firstLive"] is False
    assert out["askedAfterPause"] == 1 and out["shown"] == [[20, "GHOST"]]
    assert out["lateShown"] is False
    assert out["emptyDoc"] is False


# ── wiring ───────────────────────────────────────────────────────────────────

def test_the_window_wires_completions_and_their_settings():
    src = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    for needle in ("import * as CC from './codeComplete.js';",
                   "CC.completeExtension(_cm, {", "enabled: () => _completeOn(),",
                   "delay: () => _settings.complete_delay,",
                   "'/api/code/complete'", "'/api/code/complete/info'",
                   "['complete_model', 'Completion model', 'models'],",
                   "['tab_complete', ", "['complete_delay', ",
                   "'Turn Tab completions on or off'",
                   "await _api('/api/auth/settings', { method: 'POST', body });\n        invalidateSettings();",
                   "if (!status || !status.is_admin) return null;"):
        assert needle in src, needle
    comp = (ROOT / "static" / "js" / "codeComplete.js").read_text(encoding="utf-8")
    assert "cm.state.Prec.highest(cm.view.keymap.of([" in comp and "{ key: 'Tab'" in comp
    chat = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
    assert "models: () => _models.map((m) => ({ ...m }))," in chat
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    assert ".cde-ghost {" in css
    routes = (ROOT / "routes" / "code_routes.py").read_text(encoding="utf-8")
    assert '@router.post("/complete")' in routes and '@router.get("/complete/info")' in routes
