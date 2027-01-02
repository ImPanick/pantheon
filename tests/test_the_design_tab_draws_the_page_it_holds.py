# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P32: the Design tab's canvas, the server's half
(`src/code_design.py`).

The canvas draws the text the editor holds. Its frame fetches nothing, so the
stylesheets, scripts and small images a page names in the project are read
from the person's workstation and put inline; a reference that leaves the
project, or names the web, is left as written. The page is kept for its
owner alone and served sandboxed, with the one bridge script added. A
picture dropped on the canvas is drafted as markup by the model set in
Settings → Vision, and comes back without scripts or handlers.

Driven (`Law 20`): the pure half directly, and the routes against the real
workstation daemon, with the project's files on its disk.
"""
from __future__ import annotations

import asyncio
import base64
import os
import subprocess

import pytest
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


def test_a_pick_survives_only_an_unchanged_xaml_control_under_the_pointer():
    """The palette can finish drawing a dropped button between press and release."""
    from test_the_command_palette_in_a_browser import NODE, ROOT, _SKIP

    if NODE is None:
        pytest.skip(_SKIP)
    canvas = ('<body><div class="xw-window" data-pd="1">'
              '<span data-pd="261" data-pd-leaf>Hello from XAML</span>'
              '<button data-pd="402" data-pd-leaf>Button</button></div></body>')
    script = r"""
const { chromium } = require('playwright');
const assert = require('node:assert/strict');
(async () => {
  const browser = await chromium.launch();
  try {
    const page = await browser.newPage({ hasTouch: true });
    await page.setContent('<iframe sandbox="allow-scripts"></iframe>');
    await page.evaluate(html => {
      const frame = document.querySelector('iframe');
      window.events = [];
      window.send = data => frame.contentWindow.postMessage(data, '*');
      window.addEventListener('message', e => {
        if (e.source === frame.contentWindow && e.data?.pantheonDesign) events.push(e.data);
      });
      frame.srcdoc = html;
    }, process.env.BRIDGED);
    await page.waitForFunction(() => events.some(e => e.type === 'ready'));
    const frame = page.frameLocator('iframe');
    const text = frame.locator('span'), button = frame.locator('button');
    // A reply on the same message channel fences preceding draws and picks.
    let seq = 0;
    async function flush(...messages) {
      await page.evaluate(({ messages, id }) => {
        messages.forEach(send);
        send({ type: 'where', id, x: -1, y: -1 });
      }, { messages, id: ++seq });
      await page.waitForFunction(id => events.some(e => e.type === 'where' && e.id === id), seq);
    }
    async function picks(expected) {
      await flush();
      const result = await page.evaluate(() => events.splice(0).filter(e => e.type === 'pick').map(e => e.at));
      assert.deepEqual(result, expected);
    }
    const draw = { type: 'draw', html: process.env.CANVAS };
    async function hold() {
      await text.hover();
      await page.mouse.down();
    }
    await hold();
    await flush(draw, draw);
    await picks([]); // pressing alone does not select
    await page.mouse.up();
    await picks([261]);
    await hold();
    await flush(draw);
    await button.hover();
    await page.mouse.up();
    await picks([]);
    await hold();
    await flush({ ...draw, html: draw.html.replace('Hello', 'Other') });
    await page.mouse.up();
    await picks([]);
    await flush(draw);
    await hold();
    await flush({ ...draw, html: draw.html.replace('261', '260') });
    await page.mouse.up();
    await picks([]);
    await flush(draw);
    await hold();
    await flush({ type: 'pick-mode', on: false }, draw, { type: 'pick-mode', on: true });
    await page.mouse.up();
    await picks([]);
    // Use the browser's input router so implicit touch capture and
    // pointer cancellation go through the actual frame.
    const session = await page.context().newCDPSession(page);
    const touch = (type, touchPoints = []) => session.send('Input.dispatchTouchEvent', { type, touchPoints });
    const box = await text.boundingBox();
    const point = { x: box.x + box.width / 2, y: box.y + box.height / 2 };
    await text.evaluate(() => {
      window.cancels = 0;
      window.addEventListener('pointercancel', () => window.cancels++);
    });
    await touch('touchStart', [point]);
    await flush(draw);
    await touch('touchCancel');
    await picks([]);
    assert.equal(await text.evaluate(() => window.cancels), 1);
    await touch('touchStart', [point]);
    await flush(draw);
    await touch('touchEnd');
    await picks([261]);
    await button.press('Enter');
    await picks([402]);
    await text.click();
    await picks([261]);
  } finally {
    await browser.close();
  }
})().catch(e => { console.error(e); process.exitCode = 1; });
"""
    done = subprocess.run([NODE, "-"], input=script, cwd=ROOT, text=True, capture_output=True,
                          env=dict(os.environ, BRIDGED=CD.with_bridge(canvas), CANVAS=canvas), timeout=90)
    assert done.returncode == 0, done.stderr[-3000:]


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


def test_the_projects_tailwind_config_is_read_with_the_page(station):  # noqa: F811
    (station.home / "proj" / "tailwind.config.js").write_text(
        "module.exports = { theme: { extend: { colors: { ink: '#111827' } } } }")
    CD._tailwind.clear()
    with TestClient(station.app) as c:
        r = c.post("/api/code/design/page", json={"project": station.root, "path": "index.html",
                                                  "html": "<html><body><p>Hi</p></body></html>"},
                   headers={"x-test-user": "ann"})
        assert r.status_code == 200, r.text
        assert "ink: '#111827'" in r.json()["tailwind"]


PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 32
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG).decode()


def test_a_picture_is_taken_only_as_a_picture():
    assert CD.picture(PNG_URL) == (PNG, "image/png")
    for bad in (None, "", "data:text/html;base64,PGI+", "https://x.example/a.png",
                "data:image/svg+xml;base64," + base64.b64encode(b"<svg/>").decode()):
        with pytest.raises(ValueError):
            CD.picture(bad)
    with pytest.raises(ValueError):
        CD.picture("data:image/png;base64," + "A" * (CD.SKETCH_BYTES * 4 // 3 + 400))


def test_a_models_draft_is_cut_to_markup_with_no_code_in_it():
    answer = ("Here is the layout:\n```html\n<!doctype html><html><body>"
              "<div class=\"hero\" onclick=\"steal()\"><h1>Shop</h1>"
              "<script>steal()</script><style>h1{}</style>"
              "<a href=\"javascript:steal()\">Buy</a><img src=\"\" alt=\"Shoe\" onerror='x()'></div>"
              "</body></html>\n```\nHope it helps.")
    assert CD.clean_markup(answer) == '<div class="hero"><h1>Shop</h1><a href="#">Buy</a><img src="" alt="Shoe"></div>'
    assert CD.clean_markup("<section><p>Plain</p></section>") == "<section><p>Plain</p></section>"
    assert CD.clean_markup("I cannot read this picture.") == ""
    joined = CD.clean_markup("<div><scr<script>x</script>ipt>alert(1)</script></div>")
    assert "<script" not in joined.lower(), joined


def test_the_picture_goes_to_the_vision_model_and_its_markup_comes_back(station, monkeypatch):  # noqa: F811
    asked = []

    def fake_call(url, model, messages, **kw):
        asked.append((url, model, messages))
        if model == "down":
            raise ConnectionError("no route")
        return "```html\n<section style=\"padding: 16px\"><h2>Sign in</h2><script>x()</script></section>\n```"

    import src.llm_core
    monkeypatch.setattr(src.llm_core, "llm_call", fake_call)
    monkeypatch.setattr(CD, "_seeing_models", lambda owner: [("http://a", "down", None), ("http://b", "sees", None)])
    body = {"project": station.root, "path": "index.html", "image": PNG_URL}
    with TestClient(station.app) as c:
        r = c.post("/api/code/design/sketch", json=body, headers={"x-test-user": "ann"})
        assert r.status_code == 200, r.text
        assert r.json() == {"markup": '<section style="padding: 16px"><h2>Sign in</h2></section>', "model": "sees"}
        content = asked[-1][2][0]["content"]
        assert content[1]["image_url"]["url"] == PNG_URL, "the picture itself goes to the model"
        assert [m for _, m, _ in asked] == ["down", "sees"], "a model that fails hands on to the next"

        r = c.post("/api/code/design/sketch", json={**body, "image": "data:text/plain;base64,aGk="},
                   headers={"x-test-user": "ann"})
        assert r.status_code == 400

        monkeypatch.setattr(CD, "_seeing_models", lambda owner: [])
        r = c.post("/api/code/design/sketch", json=body, headers={"x-test-user": "ann"})
        assert r.status_code == 409 and "Settings → Vision" in r.json()["detail"]
