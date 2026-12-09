# SPDX-License-Identifier: AGPL-3.0-or-later
"""Renaming a user must invalidate the bearer-token cache.

rename_user updates ApiToken.owner (and every other owner-scoped row) in the
DB, but the bearer-token cache in app.py still maps each token to the OLD
owner. Without invalidating it, the renamed user's API tokens keep resolving
to the old (now non-existent) owner and can no longer reach their data until
the cache happens to refresh. The route must invalidate the cache, like the
token CRUD routes do.
"""
import sys
import types
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest


@pytest.fixture(autouse=True)
def _no_held_names(monkeypatch):
    """`B2450` checks a new name against a deleted person's leftovers in the
    real database; these tests stub it. The check has its own tests."""
    import routes.auth_routes as ar
    monkeypatch.setattr(ar, "held_or_owned", lambda *a, **k: None)


def _route(router, name):
    for r in router.routes:
        if getattr(getattr(r, "endpoint", None), "__name__", "") == name:
            return r.endpoint
    raise AssertionError(name)


@pytest.fixture
def rename_endpoint(monkeypatch):
    import routes.auth_routes as ar
    import core.database as cdb

    # Neutralize the DB owner-rename loop (no real DB needed for this test).
    monkeypatch.setattr(cdb, "SessionLocal", lambda: MagicMock())
    monkeypatch.setattr(cdb, "Base", SimpleNamespace(registry=SimpleNamespace(mappers=[])), raising=False)
    # Neutralize the JSON-prefs rename.
    pr = types.ModuleType("routes.prefs_routes")
    pr._load = lambda: {}
    pr._save = lambda d: None
    monkeypatch.setitem(sys.modules, "routes.prefs_routes", pr)

    am = MagicMock()
    am.is_admin.return_value = True
    # The real _get_current_user closure resolves the admin via the auth
    # manager (a module-level monkeypatch can't intercept a closure), so drive
    # it through the manager instead.
    am.get_username_for_token.return_value = "admin"
    am.users = {"alice": {}}
    am.rename_user.return_value = True
    return _route(ar.setup_auth_routes(am), "rename_user"), am


def _request(invalidator, am):
    # `B543`: the route asks `require_admin`, which reads the auth manager off
    # the app the middleware ran in.
    return SimpleNamespace(
        cookies={"pantheon_session": "t"},
        app=SimpleNamespace(state=SimpleNamespace(invalidate_token_cache=invalidator,
                                                  auth_manager=am)),
        state=SimpleNamespace(current_user="admin"),
    )


def test_rename_invalidates_token_cache(rename_endpoint):
    import asyncio
    endpoint, am = rename_endpoint
    called = {"n": 0}
    req = _request(lambda: called.__setitem__("n", called["n"] + 1), am)
    res = (endpoint("alice", SimpleNamespace(username="alice2"), req))
    assert res["ok"] is True and res["username"] == "alice2"
    assert called["n"] == 1, "bearer-token cache was not invalidated on rename"


def test_no_invalidator_does_not_crash(rename_endpoint):
    import asyncio
    endpoint, am = rename_endpoint
    # app.state without the hook (older wiring) must not break rename.
    req = SimpleNamespace(cookies={"pantheon_session": "t"},
                          app=SimpleNamespace(state=SimpleNamespace(auth_manager=am)),
                          state=SimpleNamespace(current_user="admin"))
    res = (endpoint("alice", SimpleNamespace(username="alice2"), req))
    assert res["ok"] is True
