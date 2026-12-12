# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2580`. A model the server has loaded was refused as one it could not load.

The owner, 2026-12-12, with a screenshot: *"Says the model can't be loaded,
when it's already loaded."* A chat, then a Deep Research start, on
`qwen/qwen3.8-27b` at an LM Studio on the LAN got HTTP 503: *"could not be
loaded on http://192.168.1.71:9945 a few minutes ago (not enough memory beside
the model already loaded?); skipped."* LM Studio's window showed that model
loaded and READY.

`llm_core` remembers, for five minutes, a model the server just refused to
load, and skips it rather than asking again (`_unloadable`). Nothing took that
mark off while it held: a model loaded by hand after the refusal, or one the
server loaded on its next try, stayed refused until the five minutes ran out.
The streamed path (every chat turn, Deep Research) did not even ask whether
room could be made (`B2510`).

Now, before either path refuses a marked model, it reads the server's own list
of loaded models. A model the server says is loaded clears the mark and the
call goes ahead; a successful answer from the model clears it too.

Driven: the real `llm_core` paths and `src/model_swap.py`, against a recorded
LM Studio (its native `/api/v1/models` list); the stream's transport is a
stand-in that answers one line.
"""
from __future__ import annotations

import asyncio
import json

import pytest

from src import llm_core as core
from src import model_swap as S

URL = "http://192.168.1.71:9945/v1/chat/completions"
MODEL = "qwen/qwen3.8-27b"
REFUSED = '{"error": "Failed to load model \\"qwen/qwen3.8-27b\\"."}'
GB = S.GB


class _Reply:
    def __init__(self, status, payload):
        self.status_code = status
        self.is_success = status < 300
        self._payload = payload

    def json(self):
        return self._payload


class LMStudio:
    """LM Studio's native model list: `loaded` is what its window shows."""

    def __init__(self):
        self.loaded = set()
        self.reads = 0

    def get_sync(self, url, **_):
        if url.endswith("/api/v1/models"):
            self.reads += 1
            return _Reply(200, {"models": [
                {"key": key, "type": "llm", "size_bytes": 17 * GB,
                 "loaded_instances": [{"id": key, "config": {}}] if key in self.loaded else []}
                for key in (MODEL, "google/gemma-3-12b")]})
        return _Reply(404, {})

    def post_sync(self, url, json=None, **_):
        return _Reply(200, {})


@pytest.fixture
def server(monkeypatch):
    from src import paced_http
    srv = LMStudio()
    monkeypatch.setattr(paced_http, "get_sync", srv.get_sync)
    monkeypatch.setattr(paced_http, "post_sync", srv.post_sync)
    monkeypatch.setattr(S, "_views", {})
    monkeypatch.setattr(S, "_auth", lambda url: None)
    monkeypatch.setattr(core, "_unloadable", {})
    return srv


def _refused():
    assert core._note_unloadable(URL, MODEL, 400, REFUSED) is True
    assert core._unloadable_reason(URL, MODEL)


def test_a_model_the_server_reports_loaded_is_not_skipped(server):
    _refused()
    S.read(URL)                       # a reading from before it loaded, still cached
    server.loaded.add(MODEL)          # then loaded (by hand, or on the server's next try)
    assert core._skip_unloadable(URL, MODEL) is None
    assert core._unloadable_reason(URL, MODEL) is None, "the mark is taken off"


def test_a_model_still_not_loaded_with_nothing_to_unload_stays_skipped(server):
    _refused()
    assert core._skip_unloadable(URL, MODEL)
    assert core._unloadable_reason(URL, MODEL)


def test_switching_unloading_off_does_not_refuse_a_loaded_model(server, monkeypatch):
    from src import settings as st
    monkeypatch.setattr(st, "get_setting",
                        lambda key, default=None: False if key == "model_swap_unload" else default)
    _refused()
    server.loaded.add(MODEL)
    assert core._skip_unloadable(URL, MODEL) is None


class _Stream:
    """One streamed answer, as a server that loaded the model sends it."""
    status_code = 200
    headers = {"content-type": "text/event-stream"}

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def aread(self):
        return b""

    async def aiter_lines(self):
        yield 'data: {"choices": [{"delta": {"content": "Hello."}}]}'
        yield "data: [DONE]"


class _Client:
    def __init__(self):
        self.posts = 0

    def stream(self, method, url, **_):
        self.posts += 1
        return _Stream()


def _chat(monkeypatch):
    client = _Client()
    monkeypatch.setattr(core, "_client_for", lambda url: client)
    monkeypatch.setattr(core, "_is_host_dead", lambda url: False)

    async def go():
        return [c async for c in core._stream_llm_inner(
            URL, MODEL, [{"role": "user", "content": "hi"}])]

    return asyncio.run(go()), client


def test_a_chat_on_a_loaded_model_is_sent_and_its_answer_clears_the_mark(server, monkeypatch):
    _refused()
    server.loaded.add(MODEL)
    chunks, client = _chat(monkeypatch)
    said = "".join(chunks)
    assert "could not be loaded" not in said
    assert client.posts == 1
    assert "Hello." in said
    assert core._unloadable_reason(URL, MODEL) is None


def test_a_chat_on_a_model_still_not_loaded_is_refused_without_asking_the_model(server, monkeypatch):
    _refused()
    chunks, client = _chat(monkeypatch)
    errors = [json.loads(c.split("data: ", 1)[1]) for c in chunks if c.startswith("event: error")]
    assert errors and "could not be loaded" in errors[0]["error"]
    assert client.posts == 0
