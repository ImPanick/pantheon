# SPDX-License-Identifier: AGPL-3.0-or-later
"""An earlier version of a reply is drawn from its text, not from stored markup.

A regenerated reply keeps its versions in the message's stored metadata, each
with its `raw` text and the markup it was drawn as. Whoever wrote the row chose
both, so the arrows between versions draw `raw`; a version that has only markup
goes through the message cleaner. The markup of a version this page drew itself
is shown again as it stood.

`variantHtml` (`chatRenderer.js`) and `_switchVariant` (`chat.js`) are cut out
of the shipped modules and run under node.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition

ROOT = Path(__file__).resolve().parents[1]
RENDERER = (ROOT / "static/js/chatRenderer.js").read_text(encoding="utf-8")
CHAT = (ROOT / "static/js/chat.js").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _shown(version, drawn_here=()):
    script = f"""
    const markdownModule = {{ processWithThinking: (t) => 'drawn:' + t, squashOutsideCode: (t) => t,
                              sanitizeAllowedHtml: (h) => 'cleaned:' + h }};
    {js_definition(RENDERER, RENDERER.index("function variantHtml("))}
    const chatRenderer = {{ variantHtml }};
    const _drawnHere = new Set({json.dumps(list(drawn_here))});
    const _renderVariantNav = () => {{}}; const sessionModule = {{ getCurrentSessionId: () => '' }};
    globalThis.window = {{}};
    {js_definition(CHAT, CHAT.index("function _switchVariant("))}
    const body = {{ innerHTML: '' }};
    const v = {json.dumps(version)};
    _switchVariant({{ dataset: {{}}, querySelector: () => body }}, [v, v], 1);
    process.stdout.write(JSON.stringify([variantHtml(v), body.innerHTML]));
    """
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout)


def test_a_version_is_drawn_from_its_text():
    assert _shown({"raw": "Hello", "html": "<b>other</b>"}) == ["drawn:Hello", "drawn:Hello"]


def test_a_version_with_only_markup_is_cleaned():
    assert _shown({"html": "<b>x</b>"}) == ["cleaned:<b>x</b>", "cleaned:<b>x</b>"]
    assert _shown({}) == ["", ""]


def test_what_this_page_drew_is_shown_as_it_stood():
    version = {"raw": "Hello", "html": "<div>sources</div><p>Hello</p>"}
    assert _shown(version, [version["html"]])[1] == version["html"]


def test_a_reload_uses_the_same_function():
    assert "innerHTML = variantHtml(v)" in RENDERER and "innerHTML = variantHtml(sv)" in RENDERER
    assert "v.html) || ''" not in RENDERER
