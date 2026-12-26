# SPDX-License-Identifier: AGPL-3.0-or-later
"""Markup somebody else wrote never becomes one of the app's own controls.

A received mail, and the raw HTML in a reply, a shared chat or a mail draft,
are drawn inside the page. The page finds its own parts by class, id and
`data-*`, so drawn markup keeps none of those names, no fixed layer and nothing
that loads by itself. What says how the text looks stays.

Both sanitisers run here for real, over a small stand-in for the parsed
document: a list of elements with attributes, which is all they touch.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.markdown_harness import harness_import

NODE = shutil.which("node")
_REPO = Path(__file__).resolve().parent.parent
_MAIL = (_REPO / "static" / "js" / "emailLibrary" / "utils.js").as_uri()
_RULE = (_REPO / "static" / "js" / "util" / "outsideHtml.js").as_uri()

pytestmark = pytest.mark.skipif(not NODE, reason="node is not on PATH")

# One element, with the DOM's own semantics for attributes and nothing else.
_DOM = """
class El {
  constructor(tag, attrs) { this.tagName = tag.toUpperCase(); this.map = new Map(Object.entries(attrs)); this.gone = false; }
  get attributes() { return [...this.map].map(([name, value]) => ({ name, value })); }
  getAttribute(n) { return this.map.has(n) ? this.map.get(n) : null; }
  setAttribute(n, v) { this.map.set(n, String(v)); }
  removeAttribute(n) { this.map.delete(n); }
  remove() { this.gone = true; }
  get firstChild() { return null; }
}
const out = (els) => els.map((e) => (e.gone ? null : { tag: e.tagName, attrs: Object.fromEntries(e.map) }));
"""


def _node(js: str):
    run = subprocess.run([NODE, "--input-type=module", "-e", js], capture_output=True,
                         text=True, cwd=str(_REPO), timeout=60)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


def _mail(*elements):
    """What `_sanitizeHtml` leaves of a mail holding `elements`."""
    return _node(_DOM + f"""
        let els = {json.dumps(elements)}.map(([t, a]) => new El(t, a));
        const doc = {{
          querySelectorAll: (sel) => (sel === '*' ? els.filter((e) => !e.gone)
            : els.filter((e) => sel.split(/\\s*,\\s*/).includes(e.tagName.toLowerCase()))),
          createElement: (t) => new El(t, {{}}),
          body: {{ innerHTML: 'x' }},
        }};
        globalThis.DOMParser = class {{ parseFromString() {{ return doc; }} }};
        const {{ _sanitizeHtml }} = await import('{_MAIL}');
        _sanitizeHtml('x');
        console.log(JSON.stringify(out(els)));
    """)


def _fragment(*elements):
    """What `sanitizeAllowedHtml` leaves of a raw fragment holding `elements`."""
    return _node(harness_import("importMarkdown") + _DOM + f"""
        const els = {json.dumps(elements)}.map(([t, a]) => new El(t, a));
        globalThis.window = {{ location: {{ origin: 'http://localhost' }}, katex: null }};
        globalThis.MutationObserver = class {{ observe() {{}} }};
        globalThis.document = {{ readyState: 'loading', addEventListener() {{}}, createElement: () => ({{
          innerHTML: '', content: {{ querySelectorAll: () => els.filter((e) => !e.gone) }} }}) }};
        const md = await importMarkdown();
        md.sanitizeAllowedHtml('x');
        console.log(JSON.stringify(out(els)));
    """)


_CONTROL = ("button", {"class": "copy-code", "data-code": "date", "data-lang": "txt", "type": "button"})
_NAMED = ("div", {"id": "toast", "class": "modal email-summary-panel", "title": "Hello", "align": "left"})
_LAYERS = [
    ("div", {"style": "position:fixed; inset:0; margin:4px"}),
    ("div", {"style": "p\\6f sition:fixed; margin:4px"}),
    ("div", {"style": "/**/position:fixed; margin:4px"}),
    ("div", {"popover": "", "style": "display:block; margin:4px"}),
]


@pytest.mark.parametrize("drawn", [_mail, _fragment], ids=["mail", "fragment"])
def test_a_control_of_the_app_is_only_text_when_someone_else_wrote_it(drawn):
    button, named = drawn(_CONTROL, _NAMED)
    assert button["attrs"] == {"type": "button"}
    assert named["attrs"] == {"title": "Hello", "align": "left"}


@pytest.mark.parametrize("drawn", [_mail, _fragment], ids=["mail", "fragment"])
def test_outside_markup_stays_in_its_place_on_the_page(drawn):
    for left in drawn(*_LAYERS):
        assert "position" not in left["attrs"].get("style", "") and "\\" not in left["attrs"].get("style", "")
        assert "popover" not in left["attrs"]
        assert "margin:4px" in left["attrs"]["style"], "the rest of the style is the sender's"


@pytest.mark.parametrize("drawn", [_mail, _fragment], ids=["mail", "fragment"])
def test_a_style_or_an_attribute_loads_nothing(drawn):
    cell, div = drawn(("td", {"background": "/a.png", "width": "20"}),
                      ("div", {"style": "background-image:url(/a.png); padding:2px", "poster": "/a.png"}))
    assert cell["attrs"] == {"width": "20"}
    assert div["attrs"] == {"style": "padding:2px"}


def test_only_a_picture_in_a_mail_names_a_file_and_it_waits_for_a_press():
    video, field, image = _mail(("video", {"src": "/a.mp4"}), ("input", {"type": "image", "src": "/a.png"}),
                                ("img", {"src": "https://example.test/a.png", "alt": "A"}))
    assert "src" not in video["attrs"] and "src" not in field["attrs"]
    assert image["attrs"] == {"src": "https://example.test/a.png", "alt": "A"}


def test_a_mail_keeps_the_marks_its_folds_and_layout_are_read_from():
    sig, forwarded, chip, table = _mail(
        ("div", {"class": "gmail_signature other", "data-smartmail": "gmail_signature"}),
        ("div", {"id": "divRplyFwdMsg", "dir": "ltr"}),
        ("div", {"class": "gmail_drive_chip"}),
        ("table", {"width": "600", "cellpadding": "0", "border": "0", "role": "presentation",
                   "style": "border-collapse:collapse; width:600px"}))
    assert sig["attrs"] == {"class": "gmail_signature", "data-smartmail": "gmail_signature"}
    assert forwarded["attrs"] == {"id": "divRplyFwdMsg", "dir": "ltr"}
    assert chip["attrs"] == {"class": "gmail_drive_chip"}
    assert table["attrs"] == {"width": "600", "cellpadding": "0", "border": "0", "role": "presentation",
                              "style": "border-collapse:collapse; width:600px"}


def test_a_fragment_keeps_what_the_renderer_and_the_mail_composer_write_into_it():
    link, ask, quote, code = _fragment(
        ("a", {"href": "#session-1", "class": "chat-link"}),
        ("button", {"type": "button", "class": "remote-img-ask", "data-remote-src": "/api/img?u=x",
                    "data-remote-alt": "A", "title": "https://example.test/a.png"}),
        ("div", {"class": "email-quoted-history", "contenteditable": "false"}),
        ("code", {"class": "language-python"}))
    assert link["attrs"] == {"href": "#session-1", "class": "chat-link"}
    assert ask["attrs"]["class"] == "remote-img-ask" and ask["attrs"]["data-remote-src"] == "/api/img?u=x"
    assert quote["attrs"] == {"class": "email-quoted-history", "contenteditable": "false"}
    assert code["attrs"] == {"class": "language-python"}


def test_a_mail_draft_keeps_how_it_is_laid_out():
    """The composer draws a mail being answered with the same cleaner, and a
    draft that loses its columns, gaps and shadows is sent without them."""
    laid_out = ("display:flex;gap:8px;column-gap:1em;justify-content:space-between;align-items:center;"
                "table-layout:fixed;float:left;box-shadow:0 2px 6px rgba(0, 0, 0, .2), inset 0 0 0 1px #0a64c8")
    kept, thrown, loads, text = _fragment(
        ("div", {"style": laid_out}),
        ("div", {"style": "box-shadow:0 0 0 9999px #000;float:left"}),
        ("div", {"style": "box-shadow:0 0 4px url(/a.png);float:left"}),
        ("div", {"style": "text-shadow:0 0 0 100vw red;float:left"}))
    assert kept["attrs"]["style"] == laid_out
    for gone in (thrown, loads, text):
        assert gone["attrs"]["style"] == "float:left"


def test_an_attribute_the_rule_does_not_know_goes():
    """The rule is a list of what stays, so a name a browser adds later is out."""
    kept = _node(f"""
        const {{ outsideAttribute }} = await import('{_RULE}');
        console.log(JSON.stringify(['popovertarget', 'commandfor', 'form', 'ping', 'autofocus', 'slot', 'name',
          'accesskey', 'onsomething', 'srcset'].filter((n) => outsideAttribute('BUTTON', n, 'x') !== null)));
    """)
    assert kept == []
