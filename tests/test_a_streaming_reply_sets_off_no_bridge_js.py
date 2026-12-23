# SPDX-License-Identifier: AGPL-3.0-or-later
"""A paragraph added to the chat cannot change a `:has()` bridge's answer, so
it does not set the bridges' page-wide searches off.

The owner, 2026-12-23: *"Performance is horrible. Audit and fix."* The shell's
browser probe (`tests/test_the_shell_keeps_up_in_a_browser.py`) found the most
expensive thing the page did while a reply streamed was `hasBridge.js`: every
element added anywhere on the page, which while streaming is each token's new
paragraph, ran all eight bridges' `querySelectorAll` over the whole page once a
frame (568 ms in a 10 s reply). A bridge's answer for a box reads only that
box's subtree, and which elements are boxes reads the box and its parent, so
`matters()` now counts an added or removed element only where it lands inside a
box or a box's parent, or is (or holds) a box itself.

Driven under node against the real module with elements that answer
`closest`, `matches` and `querySelector` as the page would.
"""

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

CASE = r"""
import { matters, BRIDGES } from './hasBridge.js';
// An element that sits inside the boxes named in `inside` (a selector list
// that it is "within"), is a box when `isBox`, and holds one when `holdsBox`.
const el = ({ inside = false, isBox = false, holdsBox = false, quiet = false } = {}) => ({
  nodeType: 1,
  closest(sel) {
    if (sel === '.cm-editor, .xterm') return quiet ? {} : null;
    return inside ? {} : null;
  },
  matches() { return isBox; },
  querySelector() { return holdsBox ? {} : null; },
  className: '',
});
const added = (target, node) => [{ type: 'childList', target, addedNodes: [node], removedNodes: [] }];
const out = {
  chatParagraph: matters(added(el(), el())),
  textOnly: matters([{ type: 'childList', target: el(), addedNodes: [{ nodeType: 3 }], removedNodes: [] }]),
  insideABox: matters(added(el({ inside: true }), el())),
  aBoxArrives: matters(added(el(), el({ isBox: true }))),
  aWindowHoldingABox: matters(added(el(), el({ holdsBox: true }))),
  aBoxLeaves: matters([{ type: 'childList', target: el(), addedNodes: [], removedNodes: [el({ isBox: true })] }]),
  inAnEditor: matters(added(el({ inside: true, quiet: true }), el({ isBox: true }))),
  watchedClass: matters([{ type: 'attributes', target: Object.assign(el(), { className: 'doclib-card-expanded' }),
                           attributeName: 'class', oldValue: '' }]),
  versionPanel: matters([{ type: 'attributes', target: Object.assign(el(), { className: 'doc-version-panel', id: 'doc-version-panel' }),
                           attributeName: 'class', oldValue: 'doc-version-panel hidden' }]),
  bridges: BRIDGES.length,
};
console.log(JSON.stringify(out));
"""


def test_only_a_change_a_bridge_can_read_sets_it_off(tmp_path):
    shutil.copy(ROOT / "static" / "js" / "hasBridge.js", tmp_path / "hasBridge.js")
    (tmp_path / "case.mjs").write_text(CASE, encoding="utf-8")
    run = subprocess.run(["node", str(tmp_path / "case.mjs")], capture_output=True, text=True,
                         timeout=30, cwd=tmp_path)
    assert run.returncode == 0, run.stderr
    got = json.loads(run.stdout.strip().splitlines()[-1])
    assert got == {
        "chatParagraph": False,        # a token's paragraph in the chat: no bridge can read it
        "textOnly": False,
        "insideABox": True,            # a card expanded inside the Library panel
        "aBoxArrives": True,
        "aWindowHoldingABox": True,    # a window opened with a header button group in it
        "aBoxLeaves": True,
        "inAnEditor": False,           # an editor's lines, as before
        "watchedClass": True,          # a class a bridge reads, as before
        "versionPanel": True,          # the document's version history opened or closed (FLAGS)
        "bridges": 8,
    }
