# SPDX-License-Identifier: AGPL-3.0-or-later
"""A live screen is open for exactly as long as its viewer may open it.

A request is asked who sent it and whether they may, every time. A live
screen is one websocket that stays up for hours, so what let it open has to
be asked again while it is open. Pinned here, through the real routes, the
real auth manager and the real daemon:

* a screen closes (4401) when the sign-in it was opened with ends: signed
  out, or every session of that person ended;
* it closes (4403) when the person's right to the workstation is taken away,
  and an admin's view of another person's screen when they stop being an admin;
* the person watched keeps seeing who is watching for as long as the stream
  is open, whether or not the watcher's page asks for anything else;
* a viewer whose sign-in and rights stand is not interrupted.
"""
from __future__ import annotations

import time

import pytest

from test_a_pair_watches_a_workstation_screen import pair_world  # noqa: F401 — fixture
from test_the_workstation_desktop_is_live import (  # noqa: F401 — fixtures
    STREAM, _connect, client_dir, kasm, live, no_chown, station)
from test_the_workstation_is_admin_controlled import (  # noqa: F401 — fixtures
    ADMIN, ALLOWED, app, as_user, auth, datadir)
from src import workstation_access as wa


@pytest.fixture(autouse=True)
def soon(monkeypatch):
    """Asked again every 50 ms here instead of every few seconds."""
    from routes import workstation_routes
    monkeypatch.setattr(workstation_routes, "VIEW_CHECK_S", 0.05, raising=False)


def _closed_with(ws, within=4.0):
    """The code the stream closes with, or None if it is still relaying."""
    from starlette.websockets import WebSocketDisconnect
    until = time.monotonic() + within
    try:
        while time.monotonic() < until:
            ws.send_bytes(b"who")
            ws.receive_bytes()
            time.sleep(0.05)
    except WebSocketDisconnect as e:
        return e.code
    return None


def _own_session(app, auth, name):
    client = as_user(app, None)
    token = auth.create_session_trusted(name)
    client.cookies.set(app.cookie_name, token)
    return client, token


def test_a_screen_closes_when_its_sign_in_ends(live, auth):
    client, token = _own_session(live, auth, ALLOWED)
    with _connect(client, STREAM, subprotocols=["binary"]) as ws:
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"person:r"
        auth.revoke_token(token)
        assert client.get("/api/workstation/desktop").status_code == 401
        assert _closed_with(ws) == 4401


def test_a_screen_closes_when_the_right_to_a_workstation_is_taken_away(live, auth):
    client, _token = _own_session(live, auth, ALLOWED)
    with _connect(client, STREAM, subprotocols=["binary"]) as ws:
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"person:r"
        try:
            assert auth.set_privileges(ALLOWED, {wa.PRIVILEGE: False})
            assert _closed_with(ws) == 4403
        finally:
            auth.set_privileges(ALLOWED, {wa.PRIVILEGE: True})


def test_someone_who_stops_being_an_admin_stops_watching(live, auth):
    second = "grace"
    if second not in auth.users:
        assert auth.create_user(second, "a-long-password-1", is_admin=True)
    client, _token = _own_session(live, auth, second)
    with _connect(client, f"{STREAM}?person={ALLOWED}", subprotocols=["binary"]) as ws:
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"watch:r"
        auth.set_admin(second, False, ADMIN)
        assert client.get(f"/api/workstation/desktop?person={ALLOWED}").status_code == 403
        assert _closed_with(ws) == 4403


def test_the_person_watched_sees_who_watches_for_as_long_as_they_do(pair_world, monkeypatch):  # noqa: F811
    from src import workstation_pairs as pairs
    monkeypatch.setattr(pairs, "LAPSE_S", 1)
    monkeypatch.setattr(pairs, "MARK_EVERY_S", 0.1)
    person = as_user(pair_world, ALLOWED)
    with _connect(as_user(pair_world, ADMIN), f"{STREAM}?person={ALLOWED}",
                  subprotocols=["binary"]) as ws:
        ws.send_bytes(b"who")
        assert ws.receive_bytes() == b"watch:r"
        time.sleep(1.6)   # longer than a mark lasts
        shown = person.get("/api/workstation/watchers").json()["watchers"]
        assert [w["username"] for w in shown] == [ADMIN]
    time.sleep(1.2)
    assert person.get("/api/workstation/watchers").json()["watchers"] == []


def test_a_viewer_who_still_may_is_not_interrupted(live, auth):
    client, _token = _own_session(live, auth, ALLOWED)
    with _connect(client, STREAM, subprotocols=["binary"]) as ws:
        assert _closed_with(ws, within=0.6) is None
