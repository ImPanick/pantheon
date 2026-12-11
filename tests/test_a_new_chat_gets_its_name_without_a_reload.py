# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2430` — a new chat gets its name on screen without a reload.

**What was wrong** (the owner, 2026-12-05, testing `dev` at `578cf062`:
*"new chats aren't getting auto-generated names from the LLM"*). The server
names a new chat with a second model call after its first reply
(`auto_name_session`), and the page looked at the chat list once, three
seconds after the reply. Driven on that tree with a real server and a model
that took six seconds over the title: the list said "New chat" at 3 s and the
title at 8 s, and the page, which had looked once at 3 s, kept "New chat"
until it was reloaded. A local model that is slow or still busy with the
reply answers the title call after that one look.

Two smaller things went with it: a title call that came back with no usable
title (only reasoning, or a paragraph) left the chat unnamed without a word in
the log, and a chat with no model to name it with said so only at debug level.

**What is pinned.** The page's own `needsAutoName` agrees with the server's
`needs_auto_name`; `watchForChatName` (the real function from
`static/js/sessions.js`, under node with fake timers) looks again, further
apart, while the chat is unnamed, and stops at its name or after the server's
own 60 s wait for a title; a chat that already has a name is looked at once;
the stream's end starts the watch. The server half: an answer that is not a
title is said in the log as a warning, and a slow title still lands.
"""
from __future__ import annotations

import asyncio
import json
import logging
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest

from tests.helpers.js_source import js_definition

ROOT = Path(__file__).resolve().parents[1]
SESSIONS_JS = (ROOT / "static" / "js" / "sessions.js").read_text(encoding="utf-8")
CHAT_JS = (ROOT / "static" / "js" / "chat.js").read_text(encoding="utf-8")

_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _cut(*signatures: str) -> str:
    return "\n".join(js_definition(SESSIONS_JS, SESSIONS_JS.index(sig)) for sig in signatures)


_LOOKS = SESSIONS_JS[SESSIONS_JS.index("export const CHAT_NAME_LOOKS_MS"):]
_LOOKS = _LOOKS[:_LOOKS.index(";") + 1].replace("export ", "")


def _node_run(script: str) -> dict:
    body = (
        _cut("export function needsAutoName", "export function watchForChatName").replace("export ", "")
        + "\n" + _LOOKS + "\n"
        + "let sessions = []; async function loadSessions() {}\n"
        + script
    )
    out = subprocess.run(["node", "--input-type=module"], input=body, capture_output=True,
                         text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


# A page and a server that name the same chats.
_NAMES = ["", "Chat", "Chat: notes", "New chat", "fake-model 3:29:34 AM", "qwen 14:02:11",
          "Plan the launch week", "Nobody", "New chat about bees", "Chatter"]


@_node
def test_the_page_and_the_server_agree_which_chats_still_need_a_name():
    from routes.chat_helpers import needs_auto_name
    got = _node_run(f"console.log(JSON.stringify({json.dumps(_NAMES)}.map(needsAutoName)));")
    assert got == [needs_auto_name(n) for n in _NAMES]


_CLOCK = r"""
let now = 0; const timers = [];
const wait = (fn, ms) => { timers.push({ fn, at: now + ms }); };
async function advanceTo(t) {
  for (;;) {
    timers.sort((a, b) => a.at - b.at);
    if (!timers.length || timers[0].at > t) break;
    const next = timers.shift(); now = next.at; await next.fn();
  }
  now = t;
}
"""


@_node
def test_a_slow_title_reaches_the_page_and_the_looks_stop_there():
    got = _node_run(_CLOCK + r"""
let chat = { id: 's1', name: 'New chat' };
const loads = [];
const load = async () => { loads.push(now); if (now >= 8000) chat.name = 'Spring Garden Plan'; };
watchForChatName('s1', { load, list: () => [chat], wait });
await advanceTo(120000);
console.log(JSON.stringify({ loads, name: chat.name }));
""")
    # The one look of before (3 s) saw "New chat"; the next one finds the name,
    # and nothing is asked after it.
    assert got == {"loads": [3000, 8000], "name": "Spring Garden Plan"}


@_node
def test_an_unnamed_chat_is_looked_at_until_the_servers_wait_is_over():
    got = _node_run(_CLOCK + r"""
const loads = [];
watchForChatName('s1', { load: async () => { loads.push(now); }, list: () => [{ id: 's1', name: 'New chat' }], wait });
await advanceTo(600000);
console.log(JSON.stringify({ loads, last: CHAT_NAME_LOOKS_MS[CHAT_NAME_LOOKS_MS.length - 1] }));
""")
    assert got["loads"] == [3000, 8000, 15000, 30000, 65000]
    assert got["last"] > 60000   # past `auto_name_session`'s 60 s timeout


@_node
def test_a_named_chat_and_a_failed_load_are_looked_at_once():
    got = _node_run(_CLOCK + r"""
const named = [], failed = [];
watchForChatName('s1', { load: async () => { named.push(now); }, list: () => [{ id: 's1', name: 'Taxes' }], wait });
watchForChatName('s2', { load: async () => { failed.push(now); throw new Error('offline'); }, list: () => [], wait });
await advanceTo(600000);
console.log(JSON.stringify({ named, failed }));
""")
    assert got == {"named": [3000], "failed": [3000]}


def test_the_streams_end_starts_the_watch():
    start = CHAT_JS.index("picks up auto-generated names")
    block = CHAT_JS[start:start + 600]
    assert "sessionModule.watchForChatName(streamSessionId)" in block


# ── the server half ──────────────────────────────────────────────────────────

class _Manager:
    def __init__(self):
        self.named = []

    def update_session_name(self, sid, name):
        self.named.append((sid, name))


def _sess():
    return SimpleNamespace(id="s1", endpoint_url="http://127.0.0.1:1234/v1/chat/completions",
                           model="local-model", headers={}, owner="alice",
                           history=[SimpleNamespace(role="user", content="plan a spring garden")])


def _name_with(monkeypatch, answer, delay=0.0):
    import src.llm_core as llm_core
    import src.task_endpoint as task_endpoint
    from routes.chat_helpers import auto_name_session

    async def model(url, model, messages, **kw):
        await asyncio.sleep(delay)
        return answer

    monkeypatch.setattr(llm_core, "llm_call_async", model)
    monkeypatch.setattr(task_endpoint, "resolve_side_job_endpoint",
                        lambda url, model, headers, owner=None: (url, model, headers))
    manager = _Manager()
    asyncio.run(auto_name_session(manager, _sess()))
    return manager.named


def test_a_slow_title_still_names_the_chat(monkeypatch):
    assert _name_with(monkeypatch, "Spring Garden Plan", delay=0.2) == [("s1", "Spring Garden Plan")]


@pytest.mark.parametrize("answer", ["<think>a garden, so maybe…</think>", "x" * 120])
def test_an_answer_that_is_not_a_title_is_said_in_the_log(monkeypatch, caplog, answer):
    with caplog.at_level(logging.WARNING, logger="routes.chat_helpers"):
        assert _name_with(monkeypatch, answer) == []
    said = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert any("s1 keeps its name" in m and "local-model" in m for m in said), said


def test_no_model_to_name_with_is_said_in_the_log(monkeypatch, caplog):
    import src.task_endpoint as task_endpoint
    from routes.chat_helpers import auto_name_session
    monkeypatch.setattr(task_endpoint, "resolve_side_job_endpoint",
                        lambda url, model, headers, owner=None: ("", "", {}))
    manager = _Manager()
    # `B2516`: the chat's own model names it when no side-job model can, so
    # "no model" is a chat with none of its own either.
    sess = _sess()
    sess.endpoint_url, sess.model = "", ""
    with caplog.at_level(logging.WARNING, logger="routes.chat_helpers"):
        asyncio.run(auto_name_session(manager, sess))
    assert manager.named == []
    assert any("no model to name it with" in r.getMessage() for r in caplog.records)
