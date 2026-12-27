# SPDX-License-Identifier: AGPL-3.0-or-later
"""A calendar's server is connected to at the addresses that were checked.

Any member may save a calendar address and test it. The address was checked by
one lookup of its name, and the connection then looked the name up again, so
the answer that was checked was not always the one that was used. The check now
sits where the connection takes its address, for the test and for the sync. A
tailnet address (100.64.0.0/10) is a private one here as it is for mail: for
an install that allows private calendars, or a person who may reach them.
"""
from __future__ import annotations

import asyncio
import http.server
import socket
import threading

import pytest

from src import caldav_sync

NAME = "calendar.example.com"
PUBLIC = "93.184.216.34"


@pytest.fixture
def machine():
    """A service on this machine, and every request that reached it."""
    seen = []

    class _Service(http.server.BaseHTTPRequestHandler):
        def do_PROPFIND(self):  # noqa: N802
            seen.append(self.command)
            self.send_response(207)
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_PROPFIND

        def log_message(self, *_a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Service)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield srv.server_address[1], seen
    srv.shutdown()
    srv.server_close()


@pytest.fixture
def name_that_moves(monkeypatch):
    """`NAME` answers its first lookup with a public address and every later
    one with this machine's."""
    real, lookups = socket.getaddrinfo, []

    def lookup(host, port, family=0, type=0, proto=0, flags=0):
        name = host.decode() if isinstance(host, bytes) else host
        if name != NAME:
            return real(host, port, family, type, proto, flags)
        lookups.append(name)
        ip = PUBLIC if len(lookups) == 1 else "127.0.0.1"
        return [(socket.AF_INET, type or socket.SOCK_STREAM, proto or 6, "", (ip, int(port or 0)))]

    monkeypatch.setattr(socket, "getaddrinfo", lookup)
    return lookups


@pytest.fixture(autouse=True)
def members(monkeypatch):
    monkeypatch.delenv("PANTHEON_ALLOW_PRIVATE_CALDAV", raising=False)
    monkeypatch.setattr("src.mail_reach._holds", lambda owner, *_a: owner == "admin")


def test_the_test_button_connects_where_the_check_looked(machine, name_that_moves):
    import httpx
    from fastapi import FastAPI
    from routes.calendar_routes import setup_calendar_routes
    port, seen = machine
    app = FastAPI()

    @app.middleware("http")
    async def signed_in(request, call_next):
        request.state.current_user = "ben"
        request.state.api_token = False
        return await call_next(request)

    app.include_router(setup_calendar_routes())

    async def ask():
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://t") as c:
            return (await c.post("/api/calendar/test", json={
                "url": f"http://{NAME}:{port}/dav", "username": "ben", "password": "x"})).json()

    got = asyncio.run(ask())
    assert seen == [], "the calendar test reached a service on this machine"
    assert got["ok"] is False


def test_the_sync_connects_where_the_check_looked(machine, name_that_moves):
    port, seen = machine
    url = caldav_sync.validate_caldav_url(f"http://{NAME}:{port}/dav")
    client = caldav_sync._build_dav_client(url, "ben", "x")
    try:
        with pytest.raises(Exception):   # noqa: B017 — the library's own connection error
            client.request(url, "PROPFIND")
    finally:
        client.close()
    assert seen == [], "the calendar sync reached a service on this machine"


def test_a_calendar_whose_name_stays_put_is_still_reached(machine, monkeypatch):
    port, seen = machine
    real = socket.getaddrinfo
    monkeypatch.setattr(socket, "getaddrinfo", lambda host, p, *a, **k: real(
        "127.0.0.1" if host in (NAME, NAME.encode()) else host, p, *a, **k))
    monkeypatch.setattr(caldav_sync, "_validate_caldav_address", lambda _addr: None)
    client = caldav_sync._build_dav_client(f"http://{NAME}:{port}/dav", "ben", "x")
    try:
        client.request(f"http://{NAME}:{port}/dav", "PROPFIND")
    finally:
        client.close()
    assert seen == ["PROPFIND"]


@pytest.mark.parametrize("url", ["http://100.64.0.9:5232/dav", "http://[::ffff:100.64.0.9]:5232/dav"])
def test_a_tailnet_calendar_is_for_who_may_reach_private_servers(url, monkeypatch):
    with caldav_sync.asking_for("ben"), pytest.raises(ValueError, match="Private CalDAV"):
        caldav_sync.validate_caldav_url(url)
    with caldav_sync.asking_for("admin"):
        assert caldav_sync.validate_caldav_url(url) == url
    monkeypatch.setenv("PANTHEON_ALLOW_PRIVATE_CALDAV", "1")
    with caldav_sync.asking_for("ben"):
        assert caldav_sync.validate_caldav_url(url) == url


def test_a_cloud_metadata_address_is_nobodys_calendar(monkeypatch):
    monkeypatch.setenv("PANTHEON_ALLOW_PRIVATE_CALDAV", "1")
    with caldav_sync.asking_for("admin"), pytest.raises(ValueError, match="not allowed"):
        caldav_sync.validate_caldav_url("http://100.100.100.200/latest")
