# SPDX-License-Identifier: AGPL-3.0-or-later
"""A fetch of someone else's page or picture stops at its limits.

`_get_public_url` promises a body no larger than `max_bytes` and hands back
what arrived with `truncated` set. The transport under it used to read the
whole answer before the first byte reached that count, so the limit held only
what was kept, never what was read. These drive the real function against a
real socket: a long answer is left where the limit is, a declared size over the
ceiling is refused before its body, and an answer that never finishes ends at
the fetch's own time limit.

The picture route (`GET /api/img`) makes that fetch away from the event loop,
so a slow picture host is waited for by the person who asked and nobody else.
"""

from __future__ import annotations

import asyncio
import ipaddress
import socket
import threading
import time

import httpx
import pytest

from src import outbound_fetch as of

HERE = [ipaddress.ip_address("127.0.0.1")]


class _Host:
    """One HTTP answer per connection, written by `answer(conn, self)`."""

    def __init__(self, answer):
        self.sent = 0
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self._answer = answer
        self._open = True
        threading.Thread(target=self._serve, daemon=True).start()

    def _serve(self):
        while self._open:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self._one, args=(conn,), daemon=True).start()

    def _one(self, conn):
        try:
            conn.recv(65536)
            self._answer(conn, self)
        except OSError:
            pass   # the reader hung up, which is what a limit does
        finally:
            conn.close()

    def write(self, conn, data: bytes):
        conn.sendall(data)
        self.sent += len(data)

    def close(self):
        self._open = False
        self.sock.close()


@pytest.fixture
def host():
    made = []

    def _make(answer):
        made.append(_Host(answer))
        return made[-1]

    yield _make
    for h in made:
        h.close()


def _get(h, **kw):
    kw.setdefault("timeout", 5)
    return of._get_public_url(f"http://pages.example:{h.port}/", headers={},
                              resolve_public_ips=lambda _url: HERE, **kw)


def test_a_long_answer_is_left_at_the_limit(host):
    total = 64 * 1024 * 1024

    def long_answer(conn, h):
        h.write(conn, b"HTTP/1.1 200 OK\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\n")
        while h.sent < total:
            h.write(conn, b"x" * 65536)

    h = host(long_answer)
    got = _get(h, max_bytes=100_000)
    assert got.truncated and len(got.content) == 100_000
    time.sleep(0.2)
    assert h.sent < total // 2, f"{h.sent:,} bytes were read for a 100,000-byte limit"


def test_a_declared_size_over_the_ceiling_is_refused_before_its_body(host):
    size = of.WEB_FETCH_HARD_MAX_BYTES + 1

    def declared(conn, h):
        h.write(conn, f"HTTP/1.1 200 OK\r\nContent-Length: {size}\r\n\r\n".encode())
        time.sleep(3)   # the body is never sent: a reader that waits for it waits here

    h = host(declared)
    began = time.monotonic()
    with pytest.raises(of.BodyTooLargeError):
        _get(h, timeout=2)
    assert time.monotonic() - began < 1.5


def test_an_answer_that_never_finishes_ends_at_the_fetchs_time_limit(host):
    def drip(conn, h):
        h.write(conn, b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n")
        for _ in range(200):
            h.write(conn, b".")
            time.sleep(0.1)

    h = host(drip)
    began = time.monotonic()
    with pytest.raises(httpx.TimeoutException):
        _get(h, timeout=5, total_timeout=1.0)
    assert time.monotonic() - began < 3


def test_headers_that_never_finish_end_at_the_time_limit_too(host):
    def drip(conn, h):
        h.write(conn, b"HTTP/1.1 200 OK\r\nX-Slow: ")
        for _ in range(200):
            h.write(conn, b"a")
            time.sleep(0.1)

    h = host(drip)
    began = time.monotonic()
    with pytest.raises(httpx.TimeoutException):
        _get(h, timeout=5, total_timeout=1.0)
    assert time.monotonic() - began < 3


def test_a_whole_small_answer_arrives_as_it_was(host):
    def small(conn, h):
        h.write(conn, b"HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\n"
                      b"Content-Length: 12\r\n\r\n" + "héllo wörl".encode()[:12])

    got = _get(host(small))
    assert got.status_code == 200 and not got.truncated and len(got.content) == 12
    assert got.text.startswith("héllo")


def test_a_slow_picture_host_holds_up_nobody_else(monkeypatch, tmp_path):
    from fastapi import FastAPI
    from routes import image_proxy_routes as ip

    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request, call_next):
        request.state.current_user = "ana"
        return await call_next(request)

    @app.get("/ping")
    async def ping():
        return {"ok": True}

    app.include_router(ip.setup_image_proxy_routes())
    monkeypatch.setattr(ip, "remote_image_mode", lambda: ip.MODE_PROXY)
    monkeypatch.setattr(ip, "_cache_dir", lambda: tmp_path)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32

    def slow(*_a, **_k):
        time.sleep(1.5)
        return of._CappedFetch(200, httpx.Headers({"content-type": "image/png"}), png, False, None, None, "")

    monkeypatch.setattr(of, "_get_public_url", slow)

    async def go():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            began = time.monotonic()
            picture = asyncio.create_task(c.get("/api/img", params={"u": "https://pics.example/a.png"}))
            await asyncio.sleep(0.1)
            assert (await c.get("/ping")).status_code == 200
            waited = time.monotonic() - began
            got = await picture
            return waited, got

    waited, got = asyncio.run(go())
    assert got.status_code == 200 and got.content == png
    assert waited < 1.0, f"another request waited {waited:.1f}s for a picture host"
