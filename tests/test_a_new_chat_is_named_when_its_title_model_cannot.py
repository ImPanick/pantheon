# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2516` — a new chat is named even when the model set for side jobs cannot
name it, and the page waits for a title that is still being made.

**What was wrong** (the owner, 2026-12-11, testing `dev` at `5a86fde2`:
*"Chat naming isnt happening again..."*). Nothing merged since `B2430` changed
the naming code itself. What changed under it is `B2510`: every call to a local
model server now first makes room for its model, unloading the others, and a
load the server refuses is tried again once they are gone. The title is asked
of the side-job model (Background Tasks, else Utility), which on a single-GPU
LM Studio is seldom the one loaded. So the title call made the server unload
the chat's model, or was refused, or took past its 60 s; when it failed the
chat was not named at all, because nothing tried the chat's own model, which
had just answered. And the page stopped looking at 65 s, so a title that came
later stayed off screen until a reload.

**What is pinned.** A title never makes a local server swap models: when the
side-job model is not loaded and others are, the chat's own model names it. A
side-job model that fails, times out or answers with no title is followed by
the chat's own model. One title is made for a chat at a time, and
`/api/sessions` says `naming` while it is; the page keeps looking while the
server says so, up to five minutes, and stops at the name.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from tests.helpers.js_source import js_definition

ROOT = Path(__file__).resolve().parents[1]
SESSIONS_JS = (ROOT / "static" / "js" / "sessions.js").read_text(encoding="utf-8")
SESSION_ROUTES = (ROOT / "routes" / "session_routes.py").read_text(encoding="utf-8")

CHAT = ("http://host.docker.internal:1234/v1/chat/completions", "qwen3.8-27b", {})
SIDE = ("http://host.docker.internal:1234/v1/chat/completions", "qwen3-4b", {})


class _Manager:
    def __init__(self):
        self.named = []

    def update_session_name(self, sid, name):
        self.named.append((sid, name))


def _sess(sid="s1"):
    url, model, headers = CHAT
    return SimpleNamespace(id=sid, endpoint_url=url, model=model, headers=headers, owner="alice",
                           history=[SimpleNamespace(role="user", content="plan a spring garden")])


def _world(monkeypatch, answers, *, side=SIDE, loaded=("qwen3.8-27b",)):
    """`answers`: model → what its title call does (a string, or an exception
    to raise). `loaded`: what the local server has loaded."""
    import src.llm_core as llm_core
    import src.model_swap as model_swap
    import src.task_endpoint as task_endpoint

    calls = []

    async def model_call(url, model, messages, **kw):
        calls.append(model)
        await asyncio.sleep(0.01)
        got = answers[model]
        if isinstance(got, BaseException):
            raise got
        return got

    def plan(url, model, **kw):
        if model in loaded or not loaded:
            return {"action": model_swap.ACTION_NONE}
        return {"action": model_swap.ACTION_UNLOAD_IF_REFUSED, "unload": list(loaded)}

    monkeypatch.setattr(llm_core, "llm_call_async", model_call)
    monkeypatch.setattr(model_swap, "plan", plan)
    monkeypatch.setattr(task_endpoint, "resolve_side_job_endpoint",
                        lambda url, model, headers, owner=None: side)
    return calls


def _name(manager=None, sess=None):
    from routes.chat_helpers import auto_name_session
    manager = manager or _Manager()
    asyncio.run(auto_name_session(manager, sess or _sess()))
    return manager.named


# ── the server half ──────────────────────────────────────────────────────────

def test_a_title_does_not_make_the_server_swap_out_the_chats_model(monkeypatch):
    calls = _world(monkeypatch, {"qwen3.8-27b": "Spring Garden Plan", "qwen3-4b": "Garden"})
    assert _name() == [("s1", "Spring Garden Plan")]
    assert calls == ["qwen3.8-27b"]   # the side-job model, not loaded, was never asked


def test_the_side_job_model_names_it_when_it_is_already_loaded(monkeypatch):
    calls = _world(monkeypatch, {"qwen3.8-27b": "Spring Garden Plan", "qwen3-4b": "Garden Ideas"},
                   loaded=("qwen3.8-27b", "qwen3-4b"))
    assert _name() == [("s1", "Garden Ideas")]
    assert calls == ["qwen3-4b"]


@pytest.mark.parametrize("failure", [
    HTTPException(503, "LM Studio could not load qwen3-4b"),
    asyncio.TimeoutError(),
    "<think>a garden, so…</think>",
    "x" * 120,
])
def test_the_chats_own_model_names_it_when_the_side_job_model_cannot(monkeypatch, failure):
    # Loaded beside the chat's model, so it is asked first, and it fails.
    calls = _world(monkeypatch, {"qwen3.8-27b": "Spring Garden Plan", "qwen3-4b": failure},
                   loaded=("qwen3.8-27b", "qwen3-4b"))
    assert _name() == [("s1", "Spring Garden Plan")]
    assert calls == ["qwen3-4b", "qwen3.8-27b"]


def test_a_cloud_side_job_model_still_names_it_first(monkeypatch):
    calls = _world(monkeypatch, {"qwen3.8-27b": "Spring Garden Plan", "gpt-mini": "Garden Plans"},
                   side=("https://api.example.com/v1/chat/completions", "gpt-mini", {}),
                   loaded=())
    assert _name() == [("s1", "Garden Plans")]
    assert calls == ["gpt-mini"]


def test_one_title_at_a_time_for_a_chat_and_the_list_says_so(monkeypatch):
    from routes.chat_helpers import auto_name_session, naming_now

    calls = _world(monkeypatch, {"qwen3.8-27b": "Spring Garden Plan"}, side=CHAT)
    manager = _Manager()
    seen = []

    async def both():
        first = asyncio.create_task(auto_name_session(manager, _sess()))
        await asyncio.sleep(0)
        seen.append(naming_now("s1"))
        await auto_name_session(manager, _sess())   # the next turn's, while the first runs
        await first
        seen.append(naming_now("s1"))

    asyncio.run(both())
    assert calls == ["qwen3.8-27b"]
    assert manager.named == [("s1", "Spring Garden Plan")]
    assert seen == [True, False]
    # The chat list carries it, for the page's watch.
    assert '"naming": naming_now(s.id)' in SESSION_ROUTES


# ── the page half ────────────────────────────────────────────────────────────

_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _const(name: str) -> str:
    start = SESSIONS_JS.index(f"export const {name}")
    return SESSIONS_JS[start:SESSIONS_JS.index(";", start) + 1].replace("export ", "")


def _node_run(script: str) -> dict:
    cut = lambda sig: js_definition(SESSIONS_JS, SESSIONS_JS.index(sig))  # noqa: E731
    body = (
        "\n".join(cut(s) for s in ("export function needsAutoName", "export function watchForChatName"))
        .replace("export ", "")
        + "\n" + "\n".join(_const(n) for n in ("CHAT_NAME_LOOKS_MS", "CHAT_NAME_NAMING_EVERY_MS",
                                               "CHAT_NAME_LONGEST_MS"))
        + "\nlet sessions = []; async function loadSessions() {}\n"
        + r"""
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
""" + script
    )
    out = subprocess.run(["node", "--input-type=module"], input=body, capture_output=True,
                         text=True, timeout=60, check=False)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


@_node
def test_the_page_keeps_looking_while_the_server_is_still_naming():
    got = _node_run(r"""
const chat = { id: 's1', name: 'New chat', naming: true };
const loads = [];
const load = async () => { loads.push(now); if (now >= 140000) { chat.name = 'Spring Garden Plan'; chat.naming = false; } };
watchForChatName('s1', { load, list: () => [chat], wait });
await advanceTo(900000);
console.log(JSON.stringify({ loads, name: chat.name }));
""")
    assert got["name"] == "Spring Garden Plan"
    assert got["loads"][:5] == [3000, 8000, 15000, 30000, 65000]
    assert got["loads"][-1] >= 140000 and got["loads"][-1] < 160000   # stops at the name


@_node
def test_the_page_gives_up_after_five_minutes_and_at_once_when_naming_ends():
    got = _node_run(r"""
const stuck = [], ended = [];
watchForChatName('a', { load: async () => { stuck.push(now); }, list: () => [{ id: 'a', name: 'New chat', naming: true }], wait });
watchForChatName('b', { load: async () => { ended.push(now); }, list: () => [{ id: 'b', name: 'New chat', naming: false }], wait });
await advanceTo(3600000);
console.log(JSON.stringify({ stuck, ended, longest: CHAT_NAME_LONGEST_MS }));
""")
    assert got["longest"] == 300000
    assert max(got["stuck"]) <= 300000 and max(got["stuck"]) > 65000
    assert got["ended"] == [3000, 8000, 15000, 30000, 65000]
