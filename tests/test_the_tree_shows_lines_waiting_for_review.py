# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2527` — the file tree shows each pending file's lines, `-23 / +459`.

The owner, 2026-12-12: *"We should display the diffs pending review/acceptance
on the left by the file... Instead of like an "unread" notification bubble or
whatever, we should display "-23 / +459" for lines removed and lines added...
Nothing by the files to the left - mean there are no changes."*

Measured on `ee60d9ca`: the tree marked nothing, and the tab carried the number
of hunks ("1"), which read as an unread count.

Driven: the real `/api/code/pending` over a real workstation (fixtures of
`tests/test_accept_or_deny_what_an_agent_wrote.py`), `line_counts` alone, and
`codePending.js` as shipped on the real CodeMirror bundle.
"""
from __future__ import annotations

import json
import pathlib
import shutil
import subprocess

import pytest

from test_accept_or_deny_what_an_agent_wrote import (  # noqa: F401  (fixtures)
    APP, _agent_edit, _fresh, _pending, _project, code,
)
from src.code_pending import line_counts

ROOT = pathlib.Path(__file__).resolve().parents[1]


def test_line_counts_are_lines_removed_and_added():
    assert line_counts("a\nb\nc\n", "a\nB\nc\n") == (1, 1)
    assert line_counts("a\n", "a\nb\nc\nd\n") == (0, 3)
    assert line_counts("a\nb\nc\n", "a\n") == (2, 0)
    assert line_counts("", "x\ny\n") == (0, 2)
    assert line_counts("same\n", "same\n") == (0, 0)


def test_the_list_carries_each_files_counts(code):
    root = _project("ann", {"app.py": APP})
    _agent_edit(root, "return 1", "return 2\n    # and a note")
    [f] = _pending(code.client, "ann", root)["files"]
    assert (f["removed"], f["added"]) == (1, 2)


_EDITOR = r"""
import * as cm from './cm.js';
import * as PD from './codePending.js';
import { writeFileSync } from 'node:fs';

const base = 'a\nb\nc\nd\ne\n';
const agent = 'a\nB2\nc\nd\ne\nf\ng\n';       // line 2 changed, two lines added at the end
let state = cm.state.EditorState.create({
  doc: agent,
  extensions: [PD.kit(cm).comp.of(PD.mergeExtension(cm, base, { controls: false, keys: {} }))],
});
const out = {};
out.start = PD.lineCounts(cm, state);
out.label = PD.countLabel(out.start);
const first = PD.chunkAt(cm, state, state.doc.line(2).from);
state = state.update(PD.acceptSpec(cm, state, first)).state;
out.afterAccept = PD.lineCounts(cm, state);
state = state.update(PD.acceptAllSpec(cm, state)).state;
out.allAccepted = PD.lineCounts(cm, state);
const plain = cm.state.EditorState.create({ doc: 'x' });
out.noMerge = PD.lineCounts(cm, plain);
out.folders = [...PD.folderCounts(new Map([
  ['src/app/a.js', { removed: 2, added: 5 }],
  ['src/b.js', { removed: 1, added: 0 }],
  ['top.md', { removed: 0, added: 9 }],
]))];
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_editor_counts_lines_and_an_accept_takes_them_off(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(ROOT / "static" / "js" / "codePending.js", tmp_path / "codePending.js")
    (tmp_path / "run.mjs").write_text(_EDITOR, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["start"] == {"removed": 1, "added": 3}
    assert out["label"] == "-1 / +3"
    assert out["afterAccept"] == {"removed": 0, "added": 2}
    assert out["allAccepted"] == {"removed": 0, "added": 0}
    assert out["noMerge"] is None
    assert out["folders"] == [["src", {"removed": 3, "added": 5}], ["src/app", {"removed": 2, "added": 5}]]


def _fn(src: str, name: str) -> str:
    body = src[src.index(f"function {name}("):]
    return body[: body.index("\n}\n")]


def test_the_window_paints_the_counts_in_the_tree_and_the_tab():
    src = (ROOT / "static/js/codeWindow.js").read_text(encoding="utf-8")
    paint = _fn(src, "_paintTreeCounts")
    assert "PD.folderCounts" in paint and "cde-row-diff" in paint
    # A closed folder shows its sum; an open one leaves it to its files.
    assert "aria-expanded" in paint
    # Painted whenever the tree, the list or a file's hunks change.
    assert "_paintTreeCounts();" in _fn(src, "_renderTree")
    assert "_paintTreeCounts();" in _fn(src, "_paintPending")
    assert "_paintTreeCounts();" in _fn(src, "_pendingUpdate")
    # The live editor wins over the server's count, so an accept shows at once.
    counts = _fn(src, "_lineCounts")
    assert counts.index("PD.lineCounts") < counts.index("entry.removed")
    # The tab reads as lines, not as an unread count.
    assert "PD.countLabel(lines)" in src
    css = (ROOT / "static/style.css").read_text(encoding="utf-8")
    assert ".cde-row-diff {" in css and "margin-left: auto" in css.split(".cde-row-diff {")[1].split("}")[0]
