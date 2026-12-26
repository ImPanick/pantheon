# SPDX-License-Identifier: AGPL-3.0-or-later
"""The sign-in limit counts a caller, and one IPv6 network is one caller.

The limits on sign-in, sign-up and setup count by address. Over IPv6 one
customer is given a whole /64, every address of which is theirs, so counting
each address alone limited nobody. Held through the real sign-in route.
"""
from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.rate_limiter import RateLimiter
from tests.helpers.signed_in import signed_in


@pytest.fixture
def app(monkeypatch, tmp_path):
    from routes import auth_routes
    monkeypatch.setattr(auth_routes, "record_auth_event", lambda *a, **k: None)
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="ada", members=())
    monkeypatch.setattr(type(manager), "verify_password", lambda self, name, password: False)
    application = FastAPI()
    application.state.auth_manager = manager
    application.include_router(auth_routes.setup_auth_routes(manager))
    return application


def _try(app, address):
    return TestClient(app, client=(address, 40000)).post(
        "/api/auth/login", json={"username": "ada", "password": "not it"}).status_code


def test_every_address_of_one_network_shares_the_limit(app):
    answers = [_try(app, f"2a00:1450:4001:80b:{n:x}::1") for n in range(1, 21)]
    assert answers == [401] * 15 + [429] * 5
    assert _try(app, "2a00:1450:4001:80c::1") == 401      # the network next door
    assert _try(app, "198.51.100.7") == 401


def test_what_counts_as_one_caller():
    def shares(a, b):
        limiter = RateLimiter(max_requests=1, window_seconds=60)
        return limiter.check(a) and not limiter.check(b)

    assert shares("2a00:1450:4001:80b::1", "2a00:1450:4001:80b:ffff::9")
    assert shares("::ffff:203.0.113.7", "203.0.113.7")
    assert not shares("203.0.113.7", "203.0.113.8")
    assert not shares("::ffff:203.0.113.7", "::ffff:203.0.113.8")
    # A local network's /64 is everyone on it, not one of them.
    assert not shares("fd00:1::5", "fd00:1::6")
    assert not shares("fe80::5%eth0", "fe80::6%eth0")
    assert not shares("testclient", "unknown")
