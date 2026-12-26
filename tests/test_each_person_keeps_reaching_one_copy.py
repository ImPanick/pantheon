# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2464`: with more than one copy of Pantheon, each person keeps reaching one.

A chat waiting on an approval, a live agent run and the workstation desktop's
WebSocket live in the copy that started them. The router in front of the
copies (`deploy/helm/pantheon/files/router.conf.template`, run by the chart and
the Swarm stack) hashes the `pantheon_route` cookie to pick one, so the cookie
has to be the same for one person on every copy, different between people,
set when they sign in and on the next request of anyone signed in without it,
and never set at all where there is one copy (SQLite).

The router itself was run against three stand-in copies, in plain Docker and
in a Swarm stack, when this was written: one person reached one copy on every
request, two routers agreed, and a copy that stopped moved only its people
(`docs/deployment.md`). CI renders it in the chart and the stack
(`tests/test_deploy_manifests_follow_compose.py`, the `Deploy manifests` job).

Driven: the real sign-in handler with a stand-in account store, and the real
app's `AuthMiddleware` with a session the account store accepts.
"""
from __future__ import annotations

import sys

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src import route_cookie


# Patched by name, not through a module bound at import: another test may
# have imported `src.secret_storage` or `src.leader` afresh, and the code reads
# whichever is current when it runs.
@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr("src.secret_storage._load_or_create_key", lambda: b"k" * 44)
    _clear_keys()
    yield
    _clear_keys()


def _clear_keys():
    route_cookie._key.cache_clear()
    sys.modules.get("src.route_cookie", route_cookie)._key.cache_clear()


@pytest.fixture
def copies(monkeypatch):
    """More than one copy is possible: the database is not SQLite."""
    monkeypatch.setattr("src.leader.alone", lambda: False)


def test_one_person_gets_one_value_and_two_people_two(key):
    assert route_cookie.route_for("ana") == route_cookie.route_for("ana")
    assert route_cookie.route_for("ana") != route_cookie.route_for("ben")
    value = route_cookie.route_for("ana")
    assert len(value) == 32 and "ana" not in value
    int(value, 16)


def test_the_value_follows_the_instance_key(monkeypatch, key):
    # Every copy reads the same `.app_key` from the shared data directory, so
    # every copy gives one person the same value; another instance does not.
    first = route_cookie.route_for("ana")
    monkeypatch.setattr("src.secret_storage._load_or_create_key", lambda: b"z" * 44)
    _clear_keys()
    assert route_cookie.route_for("ana") != first


def test_one_copy_on_sqlite_sets_nothing(key, monkeypatch):
    monkeypatch.setattr("src.leader.alone", lambda: True)
    assert route_cookie.wanted("ana", None) is None


def test_the_cookie_is_set_only_when_missing_or_someone_elses(key, copies):
    mine = route_cookie.route_for("ana")
    assert route_cookie.wanted("ana", None) == mine
    assert route_cookie.wanted("ana", route_cookie.route_for("ben")) == mine
    assert route_cookie.wanted("ana", mine) is None
    assert route_cookie.wanted(None, None) is None


class _Accounts:
    """The parts of `AuthManager` sign-in reads."""
    load_error = None
    users = {}
    signup_enabled = False
    require_2fa = False   # `B2455`: off by default, as on a fresh install

    def verify_password(self, username, password):
        return password == "right password"

    def totp_enabled(self, username):
        return False

    def create_session_trusted(self, username, password_hash=None):
        return f"session-of-{username}"


@pytest.fixture
def sign_in(monkeypatch, tmp_path):
    from routes import auth_routes

    monkeypatch.setattr(auth_routes, "record_auth_event", lambda *a, **k: None)
    app = FastAPI()
    app.include_router(auth_routes.setup_auth_routes(_Accounts()))
    return TestClient(app)


def _set_cookies(response) -> dict[str, str]:
    out = {}
    for header in response.headers.get_list("set-cookie"):
        name, _, rest = header.partition("=")
        out[name] = header
    return out


def test_signing_in_sets_the_routing_cookie_beside_the_session(sign_in, key, copies):
    done = sign_in.post("/api/auth/login", json={"username": "ana", "password": "right password",
                                                 "remember": True})
    assert done.status_code == 200, done.text
    cookies = _set_cookies(done)
    assert "pantheon_session" in cookies or any("session-of-ana" in v for v in cookies.values())
    route = cookies["pantheon_route"]
    assert f"pantheon_route={route_cookie.route_for('ana')}" in route
    low = route.lower()
    assert "httponly" in low and "samesite=lax" in low and "path=/" in low
    assert "max-age" in low  # "remember me" keeps it as long as the session


def test_signing_in_on_one_copy_sets_no_routing_cookie(sign_in, key, monkeypatch):
    monkeypatch.setattr("src.leader.alone", lambda: True)
    done = sign_in.post("/api/auth/login", json={"username": "ana", "password": "right password"})
    assert done.status_code == 200, done.text
    assert "pantheon_route" not in _set_cookies(done)


def test_a_wrong_password_sets_no_routing_cookie(sign_in, key, copies):
    done = sign_in.post("/api/auth/login", json={"username": "ana", "password": "wrong"})
    assert done.status_code == 401
    assert "pantheon_route" not in _set_cookies(done)


@pytest.fixture
def signed_in_app(monkeypatch):
    """The real app, with a session the account store accepts as ana's."""
    from routes.auth_routes import SESSION_COOKIE
    from tests.helpers.fresh_import import import_app_in_this_test

    app_module = import_app_in_this_test(monkeypatch)

    manager = app_module.auth_manager
    monkeypatch.setattr(type(manager), "is_configured", property(lambda self: True))
    monkeypatch.setattr(manager, "validate_token", lambda token: token == "ana-session")
    monkeypatch.setattr(manager, "get_username_for_token",
                        lambda token: "ana" if token == "ana-session" else None)
    client = TestClient(app_module.app)
    client.cookies.set(SESSION_COOKIE, "ana-session")
    return client


def test_someone_signed_in_without_the_cookie_gets_it_on_their_next_request(
        signed_in_app, key, copies):
    done = signed_in_app.get("/api/nothing-answers-here")
    assert f"pantheon_route={route_cookie.route_for('ana')}" in done.headers.get("set-cookie", "")


def test_someone_with_their_own_cookie_is_not_sent_it_again(signed_in_app, key, copies):
    signed_in_app.cookies.set("pantheon_route", route_cookie.route_for("ana"))
    done = signed_in_app.get("/api/nothing-answers-here")
    assert "pantheon_route" not in done.headers.get("set-cookie", "")


def test_one_copy_never_sends_the_cookie(signed_in_app, key, monkeypatch):
    monkeypatch.setattr("src.leader.alone", lambda: True)
    done = signed_in_app.get("/api/nothing-answers-here")
    assert "pantheon_route" not in done.headers.get("set-cookie", "")


def test_on_one_copy_sign_in_reads_no_routing_cookie():
    """On one copy the request's cookies are not even read: sign-in does what
    it did before there could be more than one."""
    class _NoCookies:
        @property
        def cookies(self):
            raise AssertionError("read the cookies on one copy")

    assert route_cookie.wanted_for("ana", _NoCookies()) is None
