# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2756`. An API token made or revoked on one copy of Pantheon is made or
revoked on all of them.

Each copy keeps the active tokens in memory. Two copies were booted on
Kubernetes for `B2752`, and a token deleted in Settings answered 401 on the
copy that deleted it and 200 on the other, until that one restarted; a token
just made was refused by the copy that had not heard of it. The copies now
tell each other on the line between them, and one that cannot be told reads
the table again within seconds.
"""
from __future__ import annotations

import asyncio
import logging
import secrets

import bcrypt
import httpx
import pytest

from tests.test_copies_of_pantheon_share_a_line import _bus_on, _Hub


@pytest.fixture()
def copy_with_a_token(monkeypatch):
    """This process as one copy, holding a token whose row is already gone."""
    from tests.helpers.fresh_import import import_app_in_this_test
    from src import bus as B
    A = import_app_in_this_test(monkeypatch)
    from core.api_tokens import ACCEPTED_TOKEN_PREFIXES

    raw = ACCEPTED_TOKEN_PREFIXES[0] + secrets.token_urlsafe(32)
    thash = bcrypt.hashpw(raw.encode(), bcrypt.gensalt(4)).decode()
    monkeypatch.setattr(type(A.auth_manager), "is_configured", property(lambda self: True))
    saved, before = dict(A._token_cache), B.get()
    A._token_cache.clear()
    A._token_cache[raw[:8]] = [("tok1", thash, "alice", ["chat"])]
    A._verified_bearer.clear()
    monkeypatch.setattr(A, "_token_cache_built_version", A._token_cache_version)
    hub = _Hub()
    B._use_for_tests(_bus_on(hub, "this"))
    logging.disable(logging.CRITICAL)
    try:
        yield A, raw, _bus_on(hub, "other")
    finally:
        logging.disable(logging.NOTSET)
        B._use_for_tests(before)
        A._token_cache.clear()
        A._token_cache.update(saved)
        A._verified_bearer.clear()


def _ask(A, raw) -> int:
    async def go():
        transport = httpx.ASGITransport(app=A.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            return (await client.get("/api/no-such-route",
                                     headers={"Authorization": f"Bearer {raw}"})).status_code
    return asyncio.run(go())


def test_a_token_revoked_on_another_copy_is_refused_here_on_the_next_request(copy_with_a_token):
    A, raw, other = copy_with_a_token
    assert _ask(A, raw) == 404   # past the sign-in: the token is good here
    other.publish("tokens", {"changed": True})
    assert _ask(A, raw) == 401


def test_a_change_here_is_told_to_the_other_copies(copy_with_a_token):
    A, _raw, other = copy_with_a_token
    heard = []
    other.on("tokens", lambda body, origin: heard.append(origin))
    A.app.state.invalidate_token_cache()
    assert heard == ["this"]


def test_a_copy_that_was_not_told_reads_the_tokens_again_soon(copy_with_a_token, monkeypatch):
    """The line can be off (`PANTHEON_BUS_URL=off`) or down when a token goes."""
    A, raw, _other = copy_with_a_token
    from src import leader
    monkeypatch.setattr(A, "_token_cache_built_at", A.time.monotonic())
    monkeypatch.setattr(leader, "alone", lambda: False)
    assert _ask(A, raw) == 404
    monkeypatch.setattr(A, "_token_cache_built_at",
                        A.time.monotonic() - A._TOKEN_CACHE_SHARED_MAX_AGE_S - 1)
    assert _ask(A, raw) == 401


def test_one_copy_on_sqlite_never_reads_them_again_unasked(copy_with_a_token, monkeypatch):
    A, _raw, _other = copy_with_a_token
    monkeypatch.setattr(A, "_token_cache_built_at", 0.0)
    assert A._token_cache_stale() is False
