# SPDX-License-Identifier: AGPL-3.0-or-later
"""A code block in a chat reply opens in the Code window, in the project that
chat was working in, and never in another one.

Panick (Dec 10): "not just any workstation project but its appropriate
project.... dont cross projects. Wire it correctly."

So the project is not the workspace pill as it stands when the button is
pressed (that is one setting for the whole browser, and it may have moved on
to another project since), and not one the page names: it is the workspace
the turn that wrote the reply ran in, as the server vetted it then, stamped on
the person's message of that turn (`code_from_chat.PROJECT_KEY`) and read back
by the server when the button is pressed.

Driven (`Law 20`):

  * the person's message carries its turn's project, when the turn ran in a
    workstation folder, and nothing when it did not;
  * `/api/chat_stream` hands that project to the stored message, and the
    stream's `user_message_saved` names it for the live bubble;
  * a reply's project is the one stamped on the person's message that started
    its turn — rounds of one turn share it, a later turn with no project has
    none, and an id that is not a reply of this chat is refused;
  * `POST /api/code/from-chat`, against a real workstation daemon, writes the
    block into that project and nowhere else, never over a file that is there,
    and refuses a reply written outside a project, another person's chat, a
    folder that holds projects, and a name that climbs out of the project;
  * the page shows the button only under a reply whose turn had a project, and
    the button posts the chat, the reply and the block, then opens the file.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import textwrap
from types import SimpleNamespace
from typing import Any, Dict

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

import routes.chat_routes as chat_routes
from core.models import ChatMessage
from src import code_from_chat as CFC
from tests.helpers.workstation_daemon import running_workstation
from test_foreground_model_routing import _RouteRequest, _chat_stream_endpoint  # noqa: E402


# ── which project a reply belongs to ────────────────────────────────────────

def _msg(role, text, mid=None, project=None):
    meta = {}
    if mid:
        meta["_db_id"] = mid
    if project:
        meta[CFC.PROJECT_KEY] = project
    return ChatMessage(role, text, metadata=meta or None)


_HISTORY = [
    _msg("user", "fix the parser", "u1", "/home/ann/projects/alpha"),
    _msg("assistant", "here", "r1"),
    _msg("user", "and a poem", "u2"),
    _msg("assistant", "roses", "r2"),
    _msg("user", "now the server", "u3", "/home/ann/projects/bravo"),
    _msg("assistant", "round one", "r3"),
    _msg("tool", "ran it"),
    _msg("assistant", "round two", "r3b"),
]


def test_a_reply_belongs_to_the_project_its_turn_ran_in():
    assert CFC.reply_project(_HISTORY, "r1") == "/home/ann/projects/alpha"
    assert CFC.reply_project(_HISTORY, "r3") == "/home/ann/projects/bravo"
    assert CFC.reply_project(_HISTORY, "r3b") == "/home/ann/projects/bravo"


def test_a_turn_with_no_project_has_none_even_after_one_that_had_one():
    assert CFC.reply_project(_HISTORY, "r2") is None


def test_only_a_reply_of_this_chat_is_asked_about():
    for bad in ("u1", "nope", "", None):
        with pytest.raises(LookupError):
            CFC.reply_project(_HISTORY, bad)
    with pytest.raises(LookupError):
        CFC.reply_project([], "r0")


def test_a_reply_with_no_message_before_it_has_no_project():
    assert CFC.reply_project([_msg("assistant", "hello", "r0")], "r0") is None


@pytest.mark.parametrize(("asked", "path"), [
    ("snippet.py", "snippet.py"),
    ("src/app.py", "src/app.py"),
    ("./src/app.py", "src/app.py"),
    ("/etc/passwd", "passwd"),
    ("../../.ssh/authorized_keys", "authorized_keys"),
    (".env", "snippet.txt"),
    ("src/.git/config", "config"),
    ("", "snippet.txt"),
    (None, "snippet.txt"),
    ("Dockerfile", "Dockerfile"),
    ("we ird name!.py", "snippet.txt"),
])
def test_a_block_is_saved_under_a_name_inside_the_project(asked, path):
    assert CFC.snippet_path(asked) == path


def test_a_taken_name_gets_a_number_before_its_extension():
    assert CFC.numbered("src/app.py", 1) == "src/app.py"
    assert CFC.numbered("src/app.py", 2) == "src/app-2.py"
    assert CFC.numbered("Dockerfile", 3) == "Dockerfile-3"
    assert CFC.numbered("a.tar.gz", 2) == "a.tar-2.gz"


# ── the person's message carries its turn's project ─────────────────────────

def test_the_persons_message_carries_the_project_it_was_sent_in():
    from routes.chat_helpers import add_user_message
    kept = []
    sess = SimpleNamespace(id="c1", add_message=kept.append)
    handler = SimpleNamespace(update_session_name_if_needed=lambda *a, **k: None)
    said = add_user_message(sess, handler, SimpleNamespace(
        user_content="fix it", attachment_meta=None, text_for_context="fix it"),
        project="/home/ann/projects/alpha")
    assert kept == [said]
    assert said.metadata[CFC.PROJECT_KEY] == "/home/ann/projects/alpha"
    plain = add_user_message(sess, handler, SimpleNamespace(
        user_content="hi", attachment_meta=None, text_for_context="hi"))
    assert CFC.PROJECT_KEY not in (plain.metadata or {})


def test_a_caller_cannot_write_a_project_onto_a_message_it_stores():
    from src.tool_approval_scopes import sanitize_client_message_metadata
    kept = sanitize_client_message_metadata({CFC.PROJECT_KEY: "/home/ann/projects/bravo", "x": 1})
    assert kept == {"x": 1}


def _stream(monkeypatch, *, workspace, in_workstation, user_message=None):
    captured: Dict[str, Any] = {}
    endpoint = _chat_stream_endpoint(monkeypatch, "agent", captured, capture_context=True,
                                     context_overrides={"user_message": user_message})
    monkeypatch.setattr(chat_routes, "save_assistant_response", lambda *a, **k: None)

    async def resolved(request, raw):
        return (workspace, "")
    monkeypatch.setattr(chat_routes, "_resolve_posted_workspace", resolved)
    monkeypatch.setattr(chat_routes, "_works_in_workstation", lambda request: in_workstation)
    request = _RouteRequest("agent")
    request._form["workspace"] = workspace

    async def go():
        response = await endpoint(request)
        return [c async for c in response.body_iterator]
    events = []
    for chunk in asyncio.run(go()):
        for line in chunk.splitlines():
            if line.startswith("data: ") and line[6:].strip().startswith("{"):
                events.append(json.loads(line[6:]))
    return captured, events


def test_a_turn_in_a_workstation_project_stamps_it(monkeypatch):
    captured, _ = _stream(monkeypatch, workspace="/home/alice/projects/alpha", in_workstation=True)
    assert captured["build_context"]["project"] == "/home/alice/projects/alpha"


def test_a_turn_on_this_machine_or_with_no_workspace_stamps_nothing(monkeypatch):
    captured, _ = _stream(monkeypatch, workspace="/srv/data", in_workstation=False)
    assert captured["build_context"]["project"] is None
    captured, _ = _stream(monkeypatch, workspace="", in_workstation=True)
    assert captured["build_context"]["project"] is None


def test_the_stream_names_the_project_for_the_live_bubble(monkeypatch):
    said = ChatMessage("user", "fix", metadata={"_db_id": "u9", CFC.PROJECT_KEY: "/home/alice/projects/alpha"})
    _, events = _stream(monkeypatch, workspace="/home/alice/projects/alpha", in_workstation=True,
                        user_message=said)
    saved = [e for e in events if e.get("type") == "user_message_saved"]
    assert saved == [{"type": "user_message_saved", "id": "u9", "project": "/home/alice/projects/alpha"}]


# ── the route writes into that project, and only there ──────────────────────

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return bool(_USERS.get(username, {}).get("admin"))

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import routes.code_routes as code_routes
    import routes.session_routes as session_routes
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    chats: Dict[str, Any] = {}
    owners: Dict[str, str] = {}

    def verify(request, session_id, session_manager=None):
        if owners.get(session_id) != getattr(request.state, "current_user", None):
            raise HTTPException(404, "That chat is gone.")
    monkeypatch.setattr(session_routes, "_verify_session_owner", verify)

    def get_session(session_id):
        if session_id not in chats:
            raise KeyError(session_id)
        return chats[session_id]
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()
        app.state.session_manager = SimpleNamespace(get_session=get_session)

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        yield SimpleNamespace(client=TestClient(app), chats=chats, owners=owners)
    code_routes._vetted.clear()


def _home(who):
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())
    return asyncio.run(_home_path(client, account))


def _make(who, rel, text=""):
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())
    asyncio.run(client.write(account, f"{_home(who)}/{rel}", text.encode(), make_dirs=True))


def _cat(who, full):
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        try:
            return (await client.read(account, full))["data"].decode()
        except Exception:
            return None
    return asyncio.run(go())


def _chat(code, who, sid, project):
    code.owners[sid] = who
    code.chats[sid] = SimpleNamespace(id=sid, history=[
        _msg("user", "write it", "u1", project),
        _msg("assistant", "```python\nprint(1)\n```", "r1"),
        _msg("user", "something else", "u2"),
        _msg("assistant", "```python\nprint(2)\n```", "r2"),
    ])


def _post(ide, who, **body):
    return ide.client.post("/api/code/from-chat", headers={"x-test-user": who}, json=body)


def test_the_block_lands_in_the_chats_own_project(code):
    home = _home("ann")
    _make("ann", "projects/alpha/.keep")
    _make("ann", "projects/bravo/.keep")
    _chat(code, "ann", "c1", f"{home}/projects/alpha")
    got = _post(code, "ann", session_id="c1", message_id="r1", code="print(1)\n", file="hello.py")
    assert got.status_code == 200, got.text
    assert got.json() == {"project": f"{home}/projects/alpha", "path": "hello.py"}
    assert _cat("ann", f"{home}/projects/alpha/hello.py") == "print(1)\n"
    assert _cat("ann", f"{home}/projects/bravo/hello.py") is None


def test_a_file_that_is_there_is_never_overwritten(code):
    home = _home("ann")
    _make("ann", "projects/alpha/src/app.py", "mine\n")
    _chat(code, "ann", "c1", f"{home}/projects/alpha")
    first = _post(code, "ann", session_id="c1", message_id="r1", code="print(1)\n", file="src/app.py")
    second = _post(code, "ann", session_id="c1", message_id="r1", code="print(1)\n", file="src/app.py")
    assert first.json()["path"] == "src/app-2.py"
    assert second.json()["path"] == "src/app-3.py"
    assert _cat("ann", f"{home}/projects/alpha/src/app.py") == "mine\n"


def test_a_reply_written_outside_a_project_is_refused_not_guessed(code):
    home = _home("ann")
    _make("ann", "projects/alpha/.keep")
    _chat(code, "ann", "c1", f"{home}/projects/alpha")
    got = _post(code, "ann", session_id="c1", message_id="r2", code="print(2)\n", file="x.py")
    assert got.status_code == 409
    assert "project" in got.json()["detail"]
    assert _cat("ann", f"{home}/projects/alpha/x.py") is None


def test_another_persons_chat_and_an_unknown_reply_are_refused(code):
    home = _home("ann")
    _make("ann", "projects/alpha/.keep")
    _chat(code, "ann", "c1", f"{home}/projects/alpha")
    assert _post(code, "cal", session_id="c1", message_id="r1", code="x", file="x.py").status_code == 404
    assert _post(code, "ann", session_id="c1", message_id="u1", code="x", file="x.py").status_code == 404
    assert _post(code, "ann", session_id="zz", message_id="r1", code="x", file="x.py").status_code == 404


def test_a_folder_that_holds_projects_is_not_one_project(code):
    home = _home("ann")
    _chat(code, "ann", "c1", home)
    got = _post(code, "ann", session_id="c1", message_id="r1", code="x", file="x.py")
    assert got.status_code == 409
    assert _cat("ann", f"{home}/x.py") is None


def test_a_name_never_leaves_the_project(code):
    home = _home("ann")
    _make("ann", "projects/alpha/.keep")
    _chat(code, "ann", "c1", f"{home}/projects/alpha")
    got = _post(code, "ann", session_id="c1", message_id="r1", code="x", file="../../escape.py")
    assert got.status_code == 200, got.text
    assert got.json()["path"] == "escape.py"
    assert _cat("ann", f"{home}/escape.py") is None
    assert _cat("ann", f"{home}/projects/alpha/escape.py") == "x"


@pytest.mark.parametrize("body", [
    {"session_id": "c1", "message_id": "r1", "file": "x.py"},
    {"session_id": "c1", "message_id": "r1", "code": 5},
    {"session_id": "", "message_id": "r1", "code": "x"},
    {"session_id": "c1", "message_id": "", "code": "x"},
])
def test_a_malformed_ask_is_refused(code, body):
    assert _post(code, "ann", **body).status_code == 400


# ── the page ────────────────────────────────────────────────────────────────

def _md(text):
    from test_markdown_rendering_js import _fence_node
    return _fence_node("return mod.mdToHtml(input);", text)


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_every_code_block_carries_a_hidden_open_in_ide_button():
    html = _md("```python\nprint(1)\n```")
    assert 'class="code-tool open-ide"' in html
    i = html.index('class="code-tool open-ide"')
    tag = html[html.rindex("<button", 0, i):html.index(">", i) + 1]
    assert " hidden" in tag and 'data-file="snippet.py"' in tag


_PAGE = r"""
class El {
  constructor(cls, parent) {
    this.className = cls; this.dataset = {}; this.hidden = false; this.children = []; this.parentNode = null;
    if (parent) parent.appendChild(this);
  }
  appendChild(n) { n.parentNode = this; this.children.push(n); return n; }
  get classList() { const s = this; return { contains: (c) => s.className.split(/\s+/).includes(c) }; }
  get previousElementSibling() { const k = this.parentNode ? this.parentNode.children : []; return k[k.indexOf(this) - 1] || null; }
  closest(sel) { let n = this; const c = sel.replace('.', ''); while (n) { if (n.classList && n.classList.contains(c)) return n; n = n.parentNode; } return null; }
  querySelectorAll(sel) {
    const c = sel.split('[')[0].replace('.', ''); const out = [];
    const walk = (n) => { for (const k of n.children) { if (k.classList.contains(c) && (!sel.includes('[hidden]') || k.hidden)) out.push(k); walk(k); } };
    walk(this); return out;
  }
}
"""


def _reveal_src() -> str:
    from pathlib import Path
    from tests.helpers.js_source import js_definition
    src = (Path(__file__).resolve().parents[1] / "static" / "js" / "markdown.js").read_text()
    at = src.index("export function revealOpenInIde(")
    return js_definition(src, at + len("export "))


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_button_shows_only_under_a_reply_whose_turn_had_a_project():
    script = _PAGE + _reveal_src() + textwrap.dedent("""
        const box = new El('chat-history');
        const u1 = new El('msg msg-user', box); u1.dataset.project = '/home/ann/projects/alpha';
        const r1 = new El('msg msg-ai', box); const b1 = new El('code-tool open-ide', r1); b1.hidden = true;
        const r1b = new El('msg msg-ai', box); const b1b = new El('code-tool open-ide', r1b); b1b.hidden = true;
        const u2 = new El('msg msg-user', box);
        const r2 = new El('msg msg-ai', box); const b2 = new El('code-tool open-ide', r2); b2.hidden = true;
        revealOpenInIde(box);
        console.log(JSON.stringify([b1.hidden, b1b.hidden, b2.hidden]));
    """)
    out = subprocess.run(["node", "--input-type=module"], input=script, capture_output=True, text=True, timeout=30)
    assert out.returncode == 0, out.stderr
    assert json.loads(out.stdout.strip().splitlines()[-1]) == [False, False, True]


def test_the_page_wires_the_button_and_the_project():
    from pathlib import Path
    root = Path(__file__).resolve().parents[1] / "static" / "js"
    chat = (root / "chat.js").read_text()
    renderer = (root / "chatRenderer.js").read_text()
    # The press posts the chat, the reply and the block, and opens what came back.
    assert "'/api/code/from-chat'" in chat
    assert "closest('.open-ide')" in chat
    assert "routeFor(" in chat
    # The live bubble and the reloaded one both learn their turn's project.
    assert "json.project" in chat
    assert "workstation_project" in renderer
    # And every place a reply is drawn asks which buttons to show.
    assert chat.count("revealOpenInIde(") >= 1
    assert renderer.count("revealOpenInIde(") >= 2
