# SPDX-License-Identifier: AGPL-3.0-or-later
"""An event's type is shown as text and its colour is a colour, whoever set them.

Both are plain stored words: the person's form writes them, and so do the API
and the assistant's calendar tool, from what it read. The month view puts the
type into the row's tooltip and the colour into its style, so the type is
escaped, and a value that is not a colour falls back to the calendar's own.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition
from tests.helpers.source_text import blank_text

_JS = Path(__file__).resolve().parents[1] / "static" / "js"
_SRC = (_JS / "calendar.js").read_text(encoding="utf-8")
_UTILS = (_JS / "calendar" / "utils.js").as_uri()
_ESC = (_JS / "util" / "escapeHtml.js").as_uri()

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not on PATH")


def _cut(start: str, end: str) -> str:
    at = _SRC.index(start)
    return _SRC[at:_SRC.index(end, at) + len(end)]


def _fn(anchor: str) -> str:
    code = blank_text(_SRC, "js")
    assert code.count(anchor) == 1, anchor
    return js_definition(_SRC, code.index(anchor))


def _run(body: str):
    run = subprocess.run(["node", "--input-type=module", "-e", f"""
        import * as utils from '{_UTILS}';
        import {{ esc }} from '{_ESC}';
        const {{ _isCalBgImage, _calBgCss, _cssColor }} = utils;
        const _e = (s) => esc(s || '');
        const _calendars = [{{ href: 'c1', color: '#123456' }}];
        {_fn("function _calColor(")}
        {body}
    """], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    return json.loads(run.stdout.strip().splitlines()[-1])


def test_the_month_view_shows_a_type_and_an_importance_as_text():
    row = _run(f"""
        let h = '';
        const t = '', _typeBadge = '', _impMark = '';
        const ev = {{ uid: 'u', summary: 'Lunch', calendar_href: 'c1',
                      event_type: 'a"><i>b</i>', importance: '"><i>', color: '' }};
        {_cut('h += `<div class="cal-event-row" draggable=', "</div>`;")}
        console.log(JSON.stringify(h));
    """)
    assert "<i>" not in row
    assert 'title="Lunch · a&quot;&gt;&lt;i&gt;b&lt;/i&gt; · &quot;&gt;&lt;i&gt;"' in row
    assert "background:#123456" in row


@pytest.mark.parametrize("stored,drawn", [
    ("#5b8abf", "#5b8abf"), ("tomato", "tomato"), ("rgb(1, 2, 3)", "rgb(1, 2, 3)"),
    ("var(--accent)", "var(--accent)"),
    ('red" title="x', "#123456"), ("red;position:fixed", "#123456"), ("url(/a.png)", "#123456"),
    (None, "#123456"),
])
def test_an_events_colour_is_a_colour_or_its_calendars(stored, drawn):
    got = _run(f"console.log(JSON.stringify(_calColor({{ calendar_href: 'c1', color: {json.dumps(stored)} }})));")
    assert got == drawn
