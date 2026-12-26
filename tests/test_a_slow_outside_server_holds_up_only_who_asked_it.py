# SPDX-License-Identifier: AGPL-3.0-or-later
"""Waiting on someone else's server never stops this one.

A search engine, a mail server, a vision model or a name lookup takes as long
to answer as it likes. These coroutines waited for one with a plain call on
the event loop, and until it answered no other request was served. Each is
driven here with an answer that takes a while, beside a clock that ticks on
the same loop: the clock has to keep ticking.
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

SLOW = 0.8
#: The longest the loop may go without running anything else, on a busy CI box.
HELD = 0.5


def _slow(answer):
    def call(*_a, **_k):
        time.sleep(SLOW)
        return answer(*_a, **_k) if callable(answer) else answer
    return call


def _beside_a_clock(make):
    """Run `make()`'s coroutine; answer it and the longest pause between ticks."""
    async def go():
        task = asyncio.create_task(make())
        longest, last = 0.0, time.monotonic()
        while not task.done():
            await asyncio.sleep(0.01)
            now = time.monotonic()
            longest, last = max(longest, now - last), now
        return await task, longest

    return asyncio.run(go())


def _app(router):
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request, call_next):
        request.state.current_user = "ana"
        request.state.api_token = False
        return await call_next(request)

    app.include_router(router)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t")


@pytest.mark.parametrize("path, body", [
    ("/api/search", {"query": "tides"}),
    ("/api/search/query", {"query": "tides", "provider": "searxng"}),
])
def test_a_search_engine(monkeypatch, path, body):
    from routes.search import search_routes as sr
    monkeypatch.setattr(sr, "comprehensive_web_search", _slow(("found", [{"url": "https://a.test"}])))
    monkeypatch.setattr(sr, "_call_provider", _slow([{"url": "https://a.test"}]))

    async def ask():
        async with _app(sr.setup_search_routes()) as c:
            return await c.post(path, json=body)

    got, longest = _beside_a_clock(ask)
    assert got.status_code == 200 and "https://a.test" in got.text
    assert longest < HELD, f"nothing else ran for {longest:.1f}s"


def test_the_address_of_a_calendar(monkeypatch):
    from routes import calendar_routes as cr

    def no(_url):
        raise ValueError("CalDAV URL host does not resolve")

    monkeypatch.setattr("src.caldav_sync.validate_caldav_url", _slow(no))

    async def ask():
        async with _app(cr.setup_calendar_routes()) as c:
            return await c.post("/api/calendar/config/accounts", json={"url": "https://cal.test", "password": "x"})

    got, longest = _beside_a_clock(ask)
    assert got.status_code == 400 and "does not resolve" in got.text
    assert longest < HELD, f"nothing else ran for {longest:.1f}s"


def test_a_model_that_describes_a_picture(monkeypatch, tmp_path):
    from src import chat_handler as ch
    picture = {"id": "p1", "name": "p.png", "mime": "image/png", "path": str(tmp_path / "p.png")}
    uploads = SimpleNamespace(resolve_upload=lambda _id, owner=None: dict(picture),
                              is_image_file=lambda *_a: True, is_audio_file=lambda *_a: False,
                              is_document_file=lambda *_a: False)
    monkeypatch.setattr(ch, "UPLOAD_DIR", str(tmp_path))
    monkeypatch.setattr(ch, "vision_answer", lambda *_a: False)
    monkeypatch.setattr(ch, "analyze_image_with_vl_result", _slow({"text": "a red boat", "model": "v"}))
    monkeypatch.setattr(ch, "build_user_content", lambda message, *_a, **_k: message)
    monkeypatch.setattr(ch, "_sync_upload_vision_to_gallery", lambda *_a, **_k: None)
    handler = ch.ChatHandler.__new__(ch.ChatHandler)
    handler.upload_handler = uploads
    sess = SimpleNamespace(owner="ana", model="text-only", endpoint_url="http://127.0.0.1:1/v1", id="s")
    got, longest = _beside_a_clock(lambda: handler.preprocess_message("what is this?", ["p1"], sess))
    assert "a red boat" in got[0]
    assert longest < HELD, f"nothing else ran for {longest:.1f}s"


def test_the_mail_server_that_sends_a_tasks_result(monkeypatch):
    from src.task_scheduler import TaskScheduler
    sent = []
    monkeypatch.setattr("routes.email_routes._resolve_send_config",
                        lambda **_k: {"from_address": "ana@example.com"})
    monkeypatch.setattr("routes.email_helpers._send_smtp_message",
                        _slow(lambda _cfg, _from, to, *_a, **_k: sent.append(to)))
    task = SimpleNamespace(id="t", name="Weekly", owner="ana")
    _none, longest = _beside_a_clock(lambda: TaskScheduler(None)._deliver_via_email("email:self", task, "done"))
    assert sent == [["ana@example.com"]]
    assert longest < HELD, f"nothing else ran for {longest:.1f}s"


class _SlowInbox:
    """A mailbox that is empty, and takes its time over every command."""

    def select(self, *_a, **_k):
        time.sleep(SLOW)
        return "OK", [b"0"]

    def uid(self, *_a):
        time.sleep(SLOW)
        return "OK", [b""]

    def logout(self):
        time.sleep(SLOW)


def test_the_inbox_a_background_pass_reads(monkeypatch):
    from routes import email_pollers as ep
    monkeypatch.setattr(ep, "_load_settings", lambda: {"email_auto_summarize": True})
    monkeypatch.setattr(ep, "_effective_settings_for_email_account", lambda stored, _id: stored)
    monkeypatch.setattr(ep, "_owner_for_email_account", lambda _id: "ana")
    monkeypatch.setattr(ep, "_imap_connect", _slow(lambda *_a, **_k: _SlowInbox()))
    said, longest = _beside_a_clock(lambda: ep._auto_summarize_pass_single_inner(account_id="a"))
    assert said == "No recent emails"
    assert longest < HELD, f"nothing else ran for {longest:.1f}s"
