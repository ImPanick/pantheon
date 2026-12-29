# SPDX-License-Identifier: AGPL-3.0-or-later
"""A request is tried on the routers whose routes begin as its path does.

FastAPI finds a route by trying every pattern of every included router in turn.
With this app's seventy or so routers that was about half of what a small
request cost the server, on the event loop everybody shares: it was the first
thing left in `scripts/load_suite.py`'s profile of a busy server. `build_routes`
now lets a request walk past a router with one look at its path. What a path
finds is the same, checked here on every route the real app has.
"""
from __future__ import annotations

from fastapi import APIRouter, FastAPI
from fastapi.testclient import TestClient

from src.app_helpers import build_routes
from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
import re
from src.app_helpers import build_routes
build_routes(app_module.app)
routers = [r for r in app_module.app.router.routes if hasattr(r, "effective_candidates")]
paths = {"/", "", "/api", "/api/", "/api/nothing/here", "/login", "/x", "/static/js/ui.js"}

def walk(router):
    for c in router.effective_candidates():
        if hasattr(c, "effective_candidates"):
            walk(c)
            continue
        own = getattr(c, "starlette_route", None) or getattr(c, "original_route", None)
        # From FastAPI 0.168 a route waits to be built, and holds its whole path compiled.
        at = c.compiled_path[1] if hasattr(c, "compiled_path") else getattr(c, "path_format", "") or getattr(own, "path", "")
        path = re.sub(r"\{[^}]*\}", "7", at)
        paths.update({path, path + "/", path + "/more", path[:-1], path.upper()})
for r in routers:
    walk(r)

different, passed_by, asked = [], 0, 0
for path in sorted(paths):
    for kind, method, root in (("http", "GET", ""), ("http", "POST", ""), ("websocket", "GET", ""), ("http", "GET", "/deep")):
        def scope():
            return {"type": kind, "method": method, "path": root + path, "root_path": root, "headers": []}
        for r in routers:
            plain = type(r).matches(r, scope())
            asked += 1
            if r.matches(scope()) != plain:
                different.append([kind, method, root + path])
            passed_by += plain[0].value == 0
RESULT.update(routers=len(routers), paths=len(paths), different=different[:10], quick=sum("matches" in vars(r) or hasattr(r, "_matches_prefix") for r in routers))
'''


def test_every_path_of_the_real_app_finds_what_it_found(tmp_path):
    seen = gated_app_probe(tmp_path, _PROBE)
    assert seen["routers"] > 60 and seen["paths"] > 2000, seen
    assert seen["different"] == []
    assert seen["quick"] > seen["routers"] * 0.8, "most routers still try every pattern"


def _app(routers=30):
    app = FastAPI()
    for n in range(routers):
        router = APIRouter(prefix=f"/r{n}")
        for m in range(5):
            router.add_api_route(f"/{m}/{{item}}", lambda item: {"item": item})
        app.include_router(router)
    app.add_api_route("/page", lambda: {"at": "page"})
    return app


def test_a_request_looks_at_the_patterns_of_its_own_router(monkeypatch):
    from fastapi import routing
    tried, candidates = [], routing._IncludedRouter.effective_candidates
    monkeypatch.setattr(routing._IncludedRouter, "effective_candidates",
                        lambda self: tried.append(self.original_router.prefix) or candidates(self))
    app = _app()
    build_routes(app)
    client = TestClient(app)
    tried.clear()
    assert client.get("/r29/4/tea").json() == {"item": "tea"}
    assert set(tried) == {"/r29"}
    tried.clear()
    assert client.get("/page").json() == {"at": "page"} and tried == []


def test_a_route_added_later_is_found():
    app, late = FastAPI(), APIRouter(prefix="/late")
    late.add_api_route("/one", lambda: 1)
    outer = APIRouter()
    outer.include_router(late)
    app.include_router(outer)
    build_routes(app)
    client = TestClient(app)
    assert client.get("/late/one").json() == 1 and client.get("/other/two").status_code == 404
    outer.add_api_route("/other/two", lambda: 2)
    late.add_api_route("/three/{n}", lambda n: n)
    assert client.get("/other/two").json() == 2
    assert client.get("/late/three/x").json() == "x"
