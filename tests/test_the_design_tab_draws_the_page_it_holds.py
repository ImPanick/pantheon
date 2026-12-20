# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P32: the Design tab's canvas, the server's half
(`src/code_design.py`).

The canvas draws the text the editor holds. Its frame fetches nothing, so the
stylesheets, scripts and small images a page names in the project are read
from the person's workstation and put inline; a reference that leaves the
project, or names the web, is left as written. The page is kept for its
owner alone and served sandboxed, with the one bridge script added.

Driven (`Law 20`): the pure half directly, and the routes against the real
workstation daemon, with the project's files on its disk.
"""
from __future__ import annotations

import asyncio

from fastapi.testclient import TestClient

from src import code_design as CD
from test_the_editor_and_the_agent_share_one_language_server import _post, station  # noqa: F401


def test_a_reference_resolves_inside_the_project_or_not_at_all():
    assert CD.resolve("pages", "../css/site.css") == "css/site.css"
    assert CD.resolve("pages", "img/a.png?v=2#x") == "pages/img/a.png"
    assert CD.resolve("", "/css/site.css") == "css/site.css"
    assert CD.resolve("", "../../etc/passwd") is None
    for ref in ("https://cdn.example/x.css", "//cdn.example/x.css", "data:image/png;base64,AA", "#top", ""):
        assert CD.resolve("", ref) is None, ref


def test_the_files_a_page_names_are_put_inline_and_the_rest_named():
    html = ('<html><head><link rel="stylesheet" href="css/site.css">'
            '<link rel="stylesheet" href="https://cdn.example/x.css"></head>'
            '<body><img src="logo.png"><img src="gone.png"><script src="app.js"></script></body></html>')
    files = {"css/site.css": b"body { color: red }", "logo.png": b"\x89PNG", "app.js": b"window.x = 1"}
    assert CD.local_refs(html, "") == ["css/site.css", "app.js", "logo.png", "gone.png"]
    page, missing = CD.inline(html, "", files)
    assert '<style data-from="css/site.css">\nbody { color: red }\n</style>' in page
    assert 'href="https://cdn.example/x.css"' in page, "the web is left as written (the frame fetches nothing)"
    assert 'src="data:image/png;base64,' in page
    assert "window.x = 1" in page
    assert missing == ["gone.png"]


def test_a_drawing_is_its_owners_alone_and_carries_the_bridge():
    async def read(p):
        return {"site.css": b"p { margin: 0 }"}.get(p)

    got = asyncio.run(CD.draw("ann", "index.html",
                              '<html><head><link rel="stylesheet" href="site.css"></head><body><p data-pd="1">Hi</p></body></html>',
                              read))
    assert "p { margin: 0 }" in got["page"] and "data-pantheon-design" not in got["page"]
    served = CD.kept("ann", got["token"])
    assert served and "data-pantheon-design" in served
    assert served.index("data-pantheon-design") < served.index("</body>")
    assert CD.kept("cal", got["token"]) is None, "another person's token draws nothing"
    assert CD.kept("ann", "not-a-token") is None


def test_the_routes_draw_from_the_workstation_and_serve_it_sandboxed(station):  # noqa: F811
    proj = station.home / "proj"
    (proj / "css").mkdir()
    (proj / "css" / "site.css").write_text("h1 { color: rebeccapurple }")
    html = '<html><head><link rel="stylesheet" href="css/site.css"></head><body><h1 data-pd="5">Hi</h1></body></html>'
    with TestClient(station.app) as c:
        r = c.post("/api/code/design/page", json={"project": station.root, "path": "index.html", "html": html},
                   headers={"x-test-user": "ann"})
        assert r.status_code == 200, r.text
        got = r.json()
        assert "rebeccapurple" in got["page"] and got["missing"] == []
        r = c.get(f"/api/code/design/page/{got['token']}", headers={"x-test-user": "ann"})
        assert r.status_code == 200 and "data-pantheon-design" in r.text and "rebeccapurple" in r.text
        assert r.headers["cache-control"] == "no-store"
        r = c.get(f"/api/code/design/page/{got['token']}", headers={"x-test-user": "cal"})
        assert r.status_code == 404
        r = c.post("/api/code/design/page", json={"project": station.root, "path": "", "html": html},
                   headers={"x-test-user": "ann"})
        assert r.status_code == 400


def test_the_frame_is_served_in_an_opaque_origin_that_fetches_nothing():
    """The same policy as the Design window's preview: its scripts run, in an
    opaque origin, with no cookie, no storage and nothing fetched."""
    from fastapi import FastAPI
    from fastapi.responses import HTMLResponse
    from core.middleware import SecurityHeadersMiddleware
    app = FastAPI()
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/api/code/design/page/{token}")
    def frame(token: str):
        return HTMLResponse("<p>x</p>")

    @app.post("/api/code/design/page")
    def draw():
        return {"token": "t"}

    with TestClient(app) as c:
        csp = c.get("/api/code/design/page/abc").headers["content-security-policy"]
        for need in ("default-src 'none'", "sandbox allow-scripts", "script-src 'unsafe-inline'",
                     "frame-ancestors 'self'"):
            assert need in csp, need
        assert "connect-src" not in csp
        assert "sandbox" not in c.post("/api/code/design/page").headers.get("content-security-policy", "")
