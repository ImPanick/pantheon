# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pressing a box in a diagram opens its link and calls nothing on the page.

A Mermaid diagram's writer is a model or another person. Its grammar has a line
that names a function of the page for a press to call; Mermaid follows it only
at the `loose` level. The vendored bundle is loaded under node with the
configuration the product gives it, and the parsed diagram is asked what each
box does. The labels' formatting and the links are as they were.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests" / "harness" / "mermaid_diagram_parse.js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

DIAGRAM = """flowchart TD
  A["<b>Open</b> the report"] --> B[Docs]
  click A call aFunction("words")
  click B href "https://example.org/docs" _blank"""


@pytest.fixture(scope="module")
def parsed(tmp_path_factory):
    cases = tmp_path_factory.mktemp("mermaid") / "cases.json"
    cases.write_text(json.dumps({"pressed": DIAGRAM}), encoding="utf-8")
    res = subprocess.run(["node", str(HARNESS), str(cases)], capture_output=True, text=True, timeout=120)
    assert res.returncode == 0, res.stderr
    return json.loads(res.stdout.strip().splitlines()[-1])


def test_a_press_calls_no_function(parsed):
    boxes = parsed["presses"]["pressed"]
    assert boxes["A"]["calls"] is False, boxes
    assert boxes["B"]["link"] == "https://example.org/docs", boxes


def test_every_scheme_keeps_the_level(parsed):
    assert {s["securityLevel"] for s in parsed["schemes"].values()} == {"strict"}, parsed["schemes"]


def test_a_diagrams_link_opens_in_a_new_tab():
    src = (ROOT / "static/js/markdown.js").read_text(encoding="utf-8")
    script = js_definition(src, src.index("function _linkDiagram(")) + """
    const a = { set: {}, setAttribute(k, v) { this.set[k] = v; } };
    _linkDiagram([{ querySelectorAll: () => [a] }, null, {}]);
    process.stdout.write(JSON.stringify(a.set));
    """
    res = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=60)
    assert res.returncode == 0, res.stderr
    assert json.loads(res.stdout) == {"target": "_blank", "rel": "noopener noreferrer"}
