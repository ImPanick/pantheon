# SPDX-License-Identifier: AGPL-3.0-or-later
"""A picture from another site waits for *Load image*, however a text names it.

`P16-08`: a remote picture in a reply, a note or a mail is a control naming its
host until the reader presses it, because fetching it tells that host the text
was read. The press fetches through this app's own `/api/img?u=…`. A text that
writes that address itself names the same remote picture, so it gets the same
control. And the control is drawn as a control, not as its own source.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.markdown_harness import harness_import

NODE = shutil.which("node")
_REPO = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not NODE, reason="node is not on PATH")

_FAR = "https%3A%2F%2Fexample.test%2Fa.png"


def _node(body: str):
    run = subprocess.run([NODE, "--input-type=module", "-e",
                          harness_import("installMarkdownDom", "importMarkdown")
                          + "installMarkdownDom();\nconst md = await importMarkdown();\n" + body],
                         capture_output=True, text=True, cwd=str(_REPO), timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


def _draw(text: str, mode: str = "ask") -> str:
    return _node(f"md.setRemoteImageMode({json.dumps(mode)});"
                 f"console.log(JSON.stringify(md.mdToHtml({json.dumps(text)})));")


@pytest.mark.parametrize("address", [
    "https://example.test/a.png",
    f"/api/img?u={_FAR}",
    f"/api/img/?u={_FAR}",
    f"/api/%69mg?u={_FAR}",
    f"http://localhost/api/img?u={_FAR}",
])
def test_a_remote_picture_is_a_control_until_it_is_pressed(address):
    html = _draw(f"look: ![A]({address}) there")
    assert "<img" not in html
    assert '<button type="button" class="remote-img-ask"' in html, "the control is drawn, not shown as text"
    assert f'data-remote-src="/api/img?u={_FAR}"' in html
    assert "Load image from example.test" in html


def test_a_picture_inside_a_folded_part_or_a_link_is_drawn_too():
    for text in (f"[![A](/api/img?u={_FAR})](https://example.test/)",
                 f"<details><summary>S</summary>\n![A](/api/img?u={_FAR})\n</details>"):
        html = _draw(text)
        assert "<img" not in html and "___" not in html
        assert 'class="remote-img-ask"' in html


def test_a_picture_written_as_html_waits_too():
    left = _node("""
        const made = [];
        const el = (tag, attrs) => ({ tagName: tag, map: new Map(Object.entries(attrs)),
          get attributes() { return [...this.map].map(([name, value]) => ({ name, value })); },
          getAttribute(n) { return this.map.has(n) ? this.map.get(n) : null; },
          setAttribute(n, v) { this.map.set(n, v); }, removeAttribute(n) { this.map.delete(n); },
          remove() {}, set outerHTML(v) { made.push(v); } });
        const els = [el('IMG', { src: '/api/img?u=%s', alt: 'A' }), el('VIDEO', { src: '/api/img?u=%s' }),
                     el('IMG', { src: '/api/upload/abc' })];
        document.createElement = () => ({ innerHTML: '', content: { querySelectorAll: () => els } });
        md.sanitizeAllowedHtml('x');
        console.log(JSON.stringify({ made: made[0] || '', video: els[1].getAttribute('src'), own: els[2].getAttribute('src') }));
    """ % (_FAR, _FAR))
    assert 'class="remote-img-ask"' in left["made"]
    assert left["video"] is None
    assert left["own"] == "/api/upload/abc", "the app's own pictures load as they always did"


def test_the_other_two_settings_still_do_what_they_say():
    proxied = _draw(f"![A](/api/img?u={_FAR})", "proxy")
    assert f'<img src="/api/img?u={_FAR}"' in proxied
    blocked = _draw(f"![A](/api/img?u={_FAR})", "block")
    assert "<img" not in blocked and '<span class="remote-img-blocked"' in blocked


def test_the_apps_own_pictures_load_as_they_always_did():
    assert '<img src="http://localhost/api/upload/abc"' in _draw("![A](/api/upload/abc)")
