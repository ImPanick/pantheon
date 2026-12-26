# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a note keeps as its colour only ever colours it.

A colour is a word (`yellow`) or `bg:` and a picture's address, and the store
holds whatever the assistant, an import or an older version wrote there. The
card puts it in a class and in `style="… url('…')"`, and a list item's id goes
into an attribute, so each is held to what it is for. The helpers are cut out
of `notes.js` and run under node; what they build is read by an HTML parser.
"""
import json
import shutil
import subprocess
from html.parser import HTMLParser
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition

ROOT = Path(__file__).resolve().parents[1]
NOTES = (ROOT / "static/js/notes.js").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _run(expr):
    names = ("_isBgImage", "_bgImageUrl", "_colorClass", "_customColorStyle", "_safeImgSrc", "_attrEsc",
             "_attrEscRaw", "_buildChecklistHtml")
    cut = "\n".join(js_definition(NOTES, NOTES.index(f"function {n}(")) for n in names)
    script = f"""
    const {{ esc: _esc }} = await import({json.dumps((ROOT / 'static/js/util/escapeHtml.js').as_uri())});
    const _uid = () => 'new';
    {cut}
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


def test_a_colour_word_is_a_class_and_nothing_else_is():
    assert _run("['yellow', 'deep-blue', '', null, 'a b', 'x\"><i>'].map(_colorClass)") == [
        "note-color-yellow", "note-color-deep-blue", "", "", "", ""]


def test_a_picture_colour_stays_inside_its_attribute_and_its_url():
    html = _run("""'<div style="' + _customColorStyle("bg:/api/x.png'); color:red\\"><i>") + '"></div>'""")
    els = _elements(html)
    assert [t for t, _ in els] == ["div"], els
    assert els[0][1]["style"].count("'") == 2 and els[0][1]["style"].count(")), url('") == 1, els
    # A picture a person picked is drawn as it was.
    assert "url('/api/upload/a1.png')" in _run("_customColorStyle('bg:/api/upload/a1.png')")


def test_a_list_items_id_stays_in_its_attribute():
    item = {"id": 'a"><i class="x">', "text": "Milk", "done": False}
    els = _elements(_run(f"_buildChecklistHtml([{json.dumps(item)}])"))
    assert [t for t, _ in els if t == "i"] == [], els
    assert [a["data-item-id"] for _, a in els if "data-item-id" in a] == [item["id"]]


def test_the_card_draws_its_colour_through_the_helpers():
    at = NOTES.index("const isBg = _isBgImage(note.color);")
    card = NOTES[at:NOTES.index("html += `<div class=\"note-card", at)]
    assert "_colorClass(note.color)" in card and "'note-color-' + note.color" not in card
