# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2464` — with more than one copy of Pantheon, each person keeps reaching one.

What a person has going lives in the copy that started it: a chat waiting on
their approval, a live agent run, the workstation desktop's WebSocket. The
router in front of the copies (the chart's and the Swarm stack's, both from
`deploy/helm/pantheon/files/router.conf.template`) picks a copy by hashing the
`pantheon_route` cookie, so every request of one person, from any browser or
phone they sign in on, reaches the same copy while it runs.

The cookie names the person without saying who: an HMAC of the username under
a key made from the instance's own `.app_key`, which every copy reads from the
shared data directory, so every copy gives one person the same value. It is
routing, not a credential: nothing reads it but the router, and a person who
changes theirs only moves themselves to another copy, which still checks their
session.

One copy (SQLite) sets no cookie: there is nothing to route between.
"""
from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache

ROUTE_COOKIE = "pantheon_route"
# Long enough that two people sharing a value is a coin nobody flips, short
# enough to be a cookie nobody notices.
_LENGTH = 32


@lru_cache(maxsize=1)
def _key() -> bytes:
    from src.secret_storage import _load_or_create_key

    # A key of its own, made from the instance key, so the instance key is
    # never used for two jobs.
    return hmac.new(_load_or_create_key(), b"pantheon-route-cookie", hashlib.sha256).digest()


def route_for(username: str) -> str:
    """The `pantheon_route` value for `username`, the same on every copy."""
    return hmac.new(_key(), username.encode("utf-8"), hashlib.sha256).hexdigest()[:_LENGTH]


def wanted(username: str | None, current: str | None) -> str | None:
    """The value to set when this request's cookie is missing or another
    person's, else None. Only with more than one copy possible."""
    if not username:
        return None
    from src import leader

    if leader.alone():
        return None
    value = route_for(username)
    return None if current == value else value


def wanted_for(username: str | None, request) -> str | None:
    """`wanted` for a request. The cookie is read only when more than one
    copy is possible, so on one copy sign-in and the middleware read nothing
    they did not read before (`B2464`)."""
    if not username:
        return None
    from src import leader

    if leader.alone():
        return None
    return wanted(username, request.cookies.get(ROUTE_COOKIE))


def set_on(response, value: str, *, secure: bool, max_age: int | None = None) -> None:
    """Set the cookie as the session cookie is set: whole site, Lax, not
    readable by the page."""
    kwargs = dict(key=ROUTE_COOKIE, value=value, httponly=True, samesite="lax",
                  secure=secure, path="/")
    if max_age:
        kwargs["max_age"] = max_age
    response.set_cookie(**kwargs)
