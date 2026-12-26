# SPDX-License-Identifier: AGPL-3.0-or-later
"""The links in a message are opened away from the event loop, one build a turn.

`build_chat_context` is a coroutine and called the preface builder in place.
The builder opens the links in the message, searches the web and reads the
document index, so while one site took its time to answer, no other request on
the server was answered at all. It now runs in a worker thread, and because one
`ChatProcessor` serves every chat and keeps what a build used on itself, each
build gets its own copy: two chats at once each report their own memories.
"""
from __future__ import annotations

import asyncio
import threading
import time
from types import SimpleNamespace

import pytest

import routes.chat_helpers as chat_helpers
from src import chat_processor as cp


@pytest.fixture
def room(monkeypatch):
    """`build_chat_context` with everything around the preface stood in for."""
    async def fake_preprocess(_handler, message, _att_ids, _sess, **_kw):
        return chat_helpers.PreprocessedMessage(
            enhanced_message=message, user_content=message, text_for_context=message,
            youtube_transcripts=[], attachment_meta=[])

    async def fake_compact(_sess, _url, _model, messages, _headers, owner=None):
        return messages, 8192, False

    monkeypatch.setattr(chat_helpers, "preprocess", fake_preprocess)
    monkeypatch.setattr(chat_helpers, "extract_preset", lambda *_a: chat_helpers.PresetInfo(
        temperature=0.7, max_tokens=1024, system_prompt="You are Pantheon.", character_name=None))
    monkeypatch.setattr(chat_helpers, "add_user_message", lambda sess, _h, pre, **_kw: sess.messages.append(
        {"role": "user", "content": pre.user_content}))
    monkeypatch.setattr(chat_helpers, "load_prefs_for_user", lambda _user: {"memory_enabled": False})
    monkeypatch.setattr(chat_helpers, "effective_user", lambda request: request.user)
    monkeypatch.setattr(chat_helpers, "normalize_model_id", lambda *_a, **_kw: None)
    monkeypatch.setattr(chat_helpers, "maybe_compact", fake_compact)
    monkeypatch.setattr(chat_helpers, "trim_for_context", lambda messages, _n: messages)

    async def ask(processor, user, message):
        sess = SimpleNamespace(endpoint_url="http://127.0.0.1:1234/v1", model="m", headers={}, messages=[])
        sess.get_context_messages = lambda: list(sess.messages)
        return await chat_helpers.build_chat_context(
            sess=sess, request=SimpleNamespace(user=user), chat_handler=SimpleNamespace(),
            chat_processor=processor, message=message, session_id=f"s-{user}")

    return ask


def test_a_slow_site_is_waited_for_by_its_own_chat_alone(room, monkeypatch):
    def slow_page(_url, *_a, **_kw):
        time.sleep(1.0)
        return {"success": True, "content": "the page", "title": "t"}

    monkeypatch.setattr(cp, "fetch_webpage_content", slow_page)
    processor = cp.ChatProcessor(None, None)

    async def go():
        turn = asyncio.create_task(room(processor, "ana", "What does https://slow.example/a say about it?"))
        longest, last = 0.0, time.monotonic()
        while not turn.done():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest, last = max(longest, now - last), now
        return longest, await turn

    longest, ctx = asyncio.run(go())
    assert any("the page" in str(m.get("content")) for m in ctx.messages), "the page never reached the turn"
    assert longest < 0.6, f"the event loop answered nobody for {longest:.1f}s"


def test_two_chats_built_at_once_each_name_their_own_memories(room, monkeypatch):
    both = threading.Barrier(2, timeout=5)

    def build(self, **kw):
        self._last_used_memories = [{"id": kw["owner"], "text": f"{kw['owner']}'s own"}]
        both.wait()   # the two builds overlap here
        return [{"role": "system", "content": "You are Pantheon."}], [], []

    monkeypatch.setattr(cp.ChatProcessor, "build_context_preface", build)
    processor = cp.ChatProcessor(None, None)

    async def go():
        return await asyncio.gather(room(processor, "ana", "what do you know of me?"),
                                    room(processor, "ben", "what do you know of me?"))

    ana, ben = asyncio.run(go())
    assert [m["id"] for m in ana.used_memories] == ["ana"]
    assert [m["id"] for m in ben.used_memories] == ["ben"]
    assert not hasattr(processor, "_last_used_memories"), "a turn's memories stayed on the shared processor"
