# SPDX-License-Identifier: AGPL-3.0-or-later
"""A research report links a source only when it is a web page.

The report page's policy allows inline script, because the page carries its
own, so what else it carries is held to more: a source whose address is not
http(s) is named and not linked, as its evidence panel already does, and the
JSON inside its script keeps the script's bounds whatever a crawled page named
its picture.
"""
import json
import re
from html.parser import HTMLParser

from src.visual_report import _json_for_script, generate_visual_report


def _page(sources):
    return generate_visual_report("Q", "# Title\n\n## One\n\nWords.\n", sources=sources, session_id="s1")


class _Doc(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.links, self.text = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.links.append(dict(attrs).get("href", ""))

    def handle_data(self, data):
        self.text.append(data)


def test_a_source_is_a_link_only_when_it_is_a_web_page():
    page = _page([{"url": "https://example.org/a", "title": "A page"},
                  {"url": "javascript:void(0)", "title": "Not a page"},
                  {"url": "library://doc-1", "title": "My notes"}])
    doc = _Doc()
    doc.feed(page)
    outside = [h for h in doc.links if not h.startswith(("#", "/"))]
    assert outside == ["https://example.org/a"], outside
    text = "".join(doc.text)
    assert "Not a page" in text and "My notes" in text


def test_the_scripts_data_never_ends_or_holds_open_the_script():
    names = ["https://p.example/a<!--<script>.png", "https://p.example/b</script>.png"]
    said = _json_for_script(names)
    assert "<" not in said and json.loads(said) == names
    page = _page([{"url": f"https://example.org/{i}", "title": "t", "image": n}
                  for i, n in enumerate(["https://p.example/hero.png", *names])])
    spare = re.search(r"var __spareImages = (.*?);\n", page).group(1)
    assert json.loads(spare) == names
