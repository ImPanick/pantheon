# SPDX-License-Identifier: AGPL-3.0-or-later
"""An HTML block that is run is drawn in a frame of no origin.

*Run* on an ```html block opens a window, and a window opened empty belongs to
the app's own origin. The page is a model's or another person's, so it goes
into a sandboxed frame inside that window, with what the document editor's
preview of the same page is given, and is never written into the window itself.
`runHTML` is cut out of `codeRunner.js` and run under node.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition

ROOT = Path(__file__).resolve().parents[1]
RUNNER = (ROOT / "static/js/codeRunner.js").read_text(encoding="utf-8")
PAGE = "<!doctype html><h1>Hi</h1><script>document.title = 'x'</script>"


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_page_is_framed_with_no_origin_and_not_written_into_the_window():
    script = f"""
    const showOutput = () => {{}}, addCloseBtn = () => {{}};
    {js_definition(RUNNER, RUNNER.index("function runHTML("))}
    const wrote = [], put = [];
    const el = (tag) => ({{ tag, style: {{}}, attrs: {{}}, setAttribute(k, v) {{ this.attrs[k] = v; }} }});
    const doc = {{ title: '', open() {{}}, close() {{}}, write: (h) => wrote.push(h), createElement: el,
                  body: {{ style: {{}}, appendChild: (n) => put.push({{ tag: n.tag, sandbox: n.attrs.sandbox, page: n.srcdoc }}) }} }};
    globalThis.window = {{ open: () => ({{ opener: {{}}, document: doc }}) }};
    runHTML({json.dumps(PAGE)}, {{}});
    process.stdout.write(JSON.stringify({{ wrote, put }}));
    """
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout)
    assert out["wrote"] == []
    [frame] = out["put"]
    assert frame["tag"] == "iframe" and frame["page"] == PAGE
    allowed = frame["sandbox"].split()
    assert "allow-same-origin" not in allowed and "allow-forms" not in allowed and "allow-top-navigation" not in allowed
    editor = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
    assert re.search(r'id="doc-html-preview"[^>]*sandbox="([^"]*)"', editor).group(1).split() == allowed
