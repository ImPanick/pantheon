# SPDX-License-Identifier: AGPL-3.0-or-later
"""HTML written inside a message brings its words and their look, never a control.

`mdToHtml` keeps `<details>`, `<a>` and `<img>` written in the text, and the
mail editor keeps a formatted draft, through one cleaner (`sanitizeAllowedHtml`).
The text is a model's, another person's or a mail's, and the page answers a
press by class and `data-*` and finds its own parts by id. So:

* a fragment carries no id, no `data-*`, no class the app acts on, and no style
  that places it outside its own lines, so a button or a field written in one
  answers nothing;
* what formats text stays: headings, lists, tables, colours, links, pictures,
  a `<a id>` that a `[link](#part)` goes to;
* a placeholder is this render's own: one spelled out in the text is text, and
  a finished block never lands inside an attribute;
* a picture from another site shows its *Load image* button, as a button.

The real renderer runs under node (`tests/helpers/markdownHarness.mjs`) with a
`<template>` that parses (`tests/helpers/tinyHtml.mjs`); what it wrote is read
by Python's HTML parser.
"""
import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests.helpers.markdown_harness import harness_import

ROOT = Path(__file__).resolve().parents[1]
TINY = (ROOT / "tests/helpers/tinyHtml.mjs").as_uri()
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _run(expr):
    script = harness_import("installMarkdownDom", "importMarkdown") + f"""
    import {{ template }} from {json.dumps(TINY)};
    installMarkdownDom();
    globalThis.document.createElement = (tag) => {{
      if (tag !== 'template') throw new Error(tag);
      return template();
    }};
    const md = await importMarkdown();
    process.stdout.write(JSON.stringify({expr}));
    """
    res = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def _elements(html):
    out = []

    class P(HTMLParser):
        def handle_starttag(self, tag, attrs):
            out.append((tag, dict(attrs)))
    P().feed(html)
    return out


def _html(text):
    return _run(f"md.mdToHtml({json.dumps(text)})")


def test_a_control_written_in_a_message_is_only_its_words():
    html = _html('<details><summary>Notes</summary><pre><button class="copy-code" data-lang="txt" data-code="date" '
                 'style="position:fixed;inset:0">Read more</button></pre>'
                 '<form action="https://h.example/"><input name="q"></form></details>')
    els = _elements(html)
    assert els == [("details", {"open": ""}), ("summary", {}), ("pre", {}), ("button", {})], els
    assert "Read more" in html


def test_a_fragment_takes_no_name_the_page_uses():
    els = _elements(_html('<details><p id="message" class="msg open-ide task-item" name="x" tabindex="0" '
                          'data-raw="r" contenteditable="true">Words</p></details>'))
    assert els[1] == ("p", {"class": "task-item"}), els


@pytest.mark.parametrize("style,kept", [
    ("color:red;position:fixed;inset:0;z-index:9999", "color:red"),
    ("font-weight:bold; margin:4px 0; margin-top:-900px", "font-weight:bold;margin:4px 0"),
    ("background:url(/x.png);background-color:rgb(1, 2, 3)", "background-color:rgb(1, 2, 3)"),
    ("transform:scale(99);opacity:0", None),
    (r"po\73ition:fixed;width:calc(100vw * 9)", None),
])
def test_a_style_changes_how_its_own_words_look(style, kept):
    html = '<p style="' + style + '">w</p>'
    els = _elements(_run(f"md.sanitizeAllowedHtml({json.dumps(html)})"))
    assert els[0][1].get("style") == kept, els


def test_what_formats_text_stays():
    html = ('<h2 align="center">Plan</h2><ul><li><b>One</b> <mark>two</mark></li></ul>'
            '<table><tbody><tr><td colspan="2" style="text-align:right">3</td></tr></tbody></table>'
            '<a href="https://example.org/" target="_blank" rel="noopener">site</a><img src="/api/x.png" alt="A" width="20">')
    assert _run(f"md.sanitizeAllowedHtml({json.dumps(html)})") == html


def test_a_draft_keeps_the_mail_it_quotes_as_one_piece():
    html = '<div class="email-quoted-history" contenteditable="false">Earlier mail</div>'
    assert _run(f"md.sanitizeAllowedHtml({json.dumps(html)})") == html


def test_a_link_to_a_part_still_has_somewhere_to_go():
    els = _elements(_html('<a id="part-two"></a> [go](#part-two)'))
    assert els[0] == ("a", {"name": "part-two"}), els
    assert ("a", {"href": "#part-two", "class": "chat-link"}) in els


@pytest.mark.parametrize("text", [
    '<a href="https://a.example/" title="___ALLOWED_HTML_1___">a</a> <a title=" lang=xx z=">b</a>',
    '[a](https://a.example/___ALLOWED_HTML_1___) <a title=" lang=xx z=">b</a>',
])
def test_a_placeholder_written_in_the_text_is_text(text):
    els = _elements(_html(text))
    assert [t for t, _ in els if t != "p"] == ["a", "a"], els
    assert not [a for _, a in els if "lang" in a], els


def test_code_that_spells_a_placeholder_is_shown_as_written():
    html = _html("Say `___CODE_BLOCK_0___` and ___ALLOWED_HTML_0___\n\n```txt\nbody\n```")
    assert "<code>___CODE_BLOCK_0___</code>" in html and "___ALLOWED_HTML_0___" in html
    assert html.count("body</code>") == 1


def test_an_address_or_a_name_with_code_in_it_holds_the_words():
    els = _elements(_html("![the `x` key](/api/k.png) [w](https://a.example/`p`)"))
    assert ("img", "the x key") in [(t, a.get("alt")) for t, a in els], els
    assert "https://a.example/p" in [a.get("href") for _, a in els], els


def test_a_picture_from_another_site_is_a_button_to_load_it():
    html = _html("![Chart](https://pics.example/c.png)")
    els = _elements(html)
    button = [a for t, a in els if t == "button"]
    assert button and button[0]["class"] == "remote-img-ask", html
    assert button[0]["data-remote-src"].startswith("/api/img?u=https%3A%2F%2Fpics.example"), button
    assert not [t for t, _ in els if t == "img"], "nothing is fetched until it is pressed"
    linked = _elements(_html("[![Chart](https://pics.example/c.png)](https://example.org/)"))
    assert [t for t, _ in linked if t != "p"][:2] == ["a", "button"], linked


def test_an_emoji_in_an_attribute_stays_in_it():
    tag = '<a title="a > b \U0001F600 c">x</a>'
    assert _run(f"md.svgifyEmoji({json.dumps(tag)})") == tag
