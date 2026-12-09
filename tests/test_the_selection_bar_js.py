# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2484` — the bar that floats over a selection in a written document
(`SELECTION_BAR` in `static/js/mdRibbon.js`, drawn in `static/js/document.js`).

What is pinned, and why each is a defect if it breaks:

  * each quick ask on the bar is one the assistant knows and one that
    works on a selection, so a press never reaches the server as an
    unknown action or an empty selection;
  * the bar waits for the selection to settle (mouse up, key up), never
    shows on a touch screen where the system's own menu sits, nor during
    the diff review, the slash menu, an open ribbon menu or a running
    request, nor over a selection of only spaces;
  * it goes the moment the writer types, scrolls or clicks elsewhere, and
    when the document leaves the writing views;
  * "Ask AI…" opens the same menu the ribbon does.
"""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC_JS = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_spec = importlib.util.spec_from_file_location("document_assist", ROOT / "src/document_assist.py")
da = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(da)


def _fn(name: str) -> str:
    start = DOC_JS.index(f"function {name}(")
    return DOC_JS[start: DOC_JS.index("\n  function ", start + 20)]


@node
def test_each_quick_ask_is_a_selection_action_the_assistant_knows():
    out = subprocess.run(
        ["node", "--input-type=module", "-e",
         "import R from './mdRibbon.js'; console.log(JSON.stringify(R.SELECTION_BAR.map((x) => x.action)));"],
        cwd=ROOT / "static/js", capture_output=True, text=True, timeout=60, check=True,
    ).stdout
    actions = json.loads(out)
    assert actions, "the bar offers nothing"
    for a in actions:
        assert a in da.ACTIONS and a in da.NEEDS_SELECTION, a


def test_the_bar_shows_only_over_a_settled_selection_with_words():
    fn = _fn("_selBarCheck")
    for cond in ("coarse", "!_ribbonShown()", "_diffModeActive", "_slash", "_assistBusy",
                 "document.getElementById('doc-md-dd-menu')", "b <= a", "!ta.value.slice(a, b).trim()"):
        assert cond in fn, cond
    assert "(pointer: coarse)" in fn
    # Settles on mouse up and key up, in both editors; never on each keystroke.
    assert "for (const ev of ['keyup', 'mouseup']) ta.addEventListener(ev, _selBarCheck);" in DOC_JS
    assert "for (const ev of ['keyup', 'mouseup']) live.addEventListener(ev, _selBarCheck);" in DOC_JS
    assert "ta.addEventListener('input', _selBarCheck)" not in DOC_JS


def test_the_bar_goes_when_the_writer_moves_on():
    assert "ta.addEventListener('input', _hideSelBar);" in DOC_JS
    assert "ta.addEventListener('scroll', _hideSelBar);" in DOC_JS
    assert "live.addEventListener('scroll', _hideSelBar, true);" in DOC_JS
    assert "if (_selBar && !_selBar.contains(e.target)) _hideSelBar();" in DOC_JS
    assert "if (!on) { _hideSelBar(); _closeSlash(); }" in _fn("_syncMdRibbon")
    assert "_hideSelBar();" in _fn("_runAssist")


def test_ask_ai_on_the_bar_opens_the_ribbons_menu():
    fn = _fn("_selBarCheck")
    assert "more.dataset.dd = 'assist';" in fn
    assert "_showMdDropdown(more)" in fn
    assert "_runAssist(it.action)" in fn
    # The bar's shadow reads a shared ink, so it is a shadow on dark palettes too.
    rule = CSS[CSS.index(".md-sel-bar {"): CSS.index("}", CSS.index(".md-sel-bar {"))]
    assert "var(--shadow-ink-" in rule
