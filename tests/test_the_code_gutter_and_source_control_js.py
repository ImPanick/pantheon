# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2324` (`code-ide` P5) — the editor's change gutter and blame
(`static/js/codeEditor.js`) and the Source Control view's lists
(`static/js/codeScm.js`), driven under node against the real CodeMirror
bundle. Pinned:

  * against the file's base, an added line, a changed line and removed lines
    each get their own mark, on the right line;
  * the marks follow typing (an unsaved edit is marked as it is made), and a
    file git does not track has none;
  * pressing a mark puts that change back as the base has it, as an edit that
    Ctrl+Z undoes;
  * blame names the cursor's line, follows the cursor, and goes at the first
    edit (its line numbers no longer hold);
  * the view's lists: a file staged and changed again is in both; an
    untracked file is a change, not staged; a conflict is a change; a hunk's
    lines are drawn as added, removed and context.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import * as cm from './cm.js';
import * as E from './codeEditor.js';
import * as S from './codeScm.js';
const out = {};
const base = ['one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'].join('\n');
// line 2 changed, NEW added as line 7, nine removed (before ten, now line 10)
const now = ['one', 'TWO', 'three', 'four', 'five', 'six', 'NEW', 'seven', 'eight', 'ten'].join('\n');
const built = E.buildExtensions(cm, { minimap: false, sticky_scroll: false }, [], {});
const F = E.gitField(cm);
let st = cm.state.EditorState.create({ doc: now, extensions: built.extensions });
out.before = E.gitChanges(cm, st);
st = st.update({ effects: F.setBase.of(base) }).state;
out.marks = E.gitChanges(cm, st);
// Typing is marked as it happens.
st = st.update({ changes: { from: st.doc.line(4).from, to: st.doc.line(4).to, insert: 'FOUR' } }).state;
out.typed = E.gitChanges(cm, st);
// Untracked: no marks.
out.untracked = E.gitChanges(cm, st.update({ effects: F.setBase.of(null) }).state);

// Pressing a mark puts the change back, undoably — through a real view-less
// dispatch: a stand-in view with the state and a dispatch.
const view = { state: st, dispatch(spec) { this.state = this.state.update(spec).state; } };
F.revert(view, view.state.doc.line(2).from);
out.reverted = view.state.doc.toString();
out.revertedMarks = E.gitChanges(cm, view.state);
const undone = cm.commands.undo({ state: view.state, dispatch: (tr) => { view.state = tr.state; } });
out.undo = undone && view.state.doc.toString();

// Blame.
let b = cm.state.EditorState.create({ doc: 'a\nb\nc', extensions: built.extensions });
const sha1 = '1'.repeat(40), sha2 = '2'.repeat(40);
const blame = { lines: [sha1, sha2, sha1], commits: { [sha1]: { author: 'Ann', time: 1764547200, summary: 'First', uncommitted: false }, [sha2]: { author: 'Bo', time: 1764633600, summary: 'Second', uncommitted: false } } };
b = b.update({ effects: F.setBlame.of(blame), selection: { anchor: 2 } }).state;
const said = (s) => { const v = s.field(F.blameField); const out2 = []; v.decos.between(0, s.doc.length, (f, t, d) => { out2.push([s.doc.lineAt(f).number, d.spec.widget.text]); }); return out2; };
out.blameLine2 = said(b);
b = b.update({ selection: { anchor: 0 } }).state;
out.blameLine1 = said(b);
b = b.update({ changes: { from: 0, insert: 'x' } }).state;
out.blameAfterEdit = said(b);

out.groups = S.groupFiles([
  { path: 'a.py', staged: 'M', unstaged: 'M' },
  { path: 'b.md', staged: null, unstaged: null, untracked: true },
  { path: 'c.txt', staged: 'R', unstaged: null, from: 'old.txt' },
  { path: 'd.c', staged: 'U', unstaged: 'U', conflict: true },
]);
out.rows = S.hunkRows({ lines: [' ctx', '-old', '+new', '\\ No newline at end of file'] });
out.label = [S.branchLabel({ repo: true, branch: 'main', ahead: 2, behind: 0 }), S.branchLabel({ repo: true, branch: null }), S.branchLabel({ repo: false })];
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-git")
    shutil.copy(ROOT / "static" / "js" / "codeEditor.js", d / "codeEditor.js")
    shutil.copy(ROOT / "static" / "js" / "codeFeel.js", d / "codeFeel.js")
    shutil.copy(ROOT / "static" / "js" / "codeScm.js", d / "codeScm.js")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_each_kind_of_change_is_marked_on_its_line(result):
    assert result["before"] == []
    kinds = {(m["kind"], m["fromLine"], m["toLine"]) for m in result["marks"]}
    assert kinds == {("modified", 2, 2), ("added", 7, 7), ("deleted", 10, 10)}


def test_the_marks_follow_typing_and_untracked_has_none(result):
    assert ("modified", 4, 4) in {(m["kind"], m["fromLine"], m["toLine"]) for m in result["typed"]}
    assert result["untracked"] == []


def test_a_mark_puts_its_change_back_undoably(result):
    assert result["reverted"].split("\n")[:4] == ["one", "two", "three", "FOUR"]
    assert all(m["fromLine"] != 2 for m in result["revertedMarks"])
    assert result["undo"].split("\n")[1] == "TWO"


def test_blame_names_the_cursors_line_until_an_edit(result):
    assert result["blameLine2"] == [[2, "Bo, 2025-12-02 · Second"]]
    assert result["blameLine1"] == [[1, "Ann, 2025-12-01 · First"]]
    assert result["blameAfterEdit"] == []


def test_the_views_lists(result):
    g = result["groups"]
    assert [f["path"] for f in g["staged"]] == ["a.py", "c.txt"]
    assert g["staged"][1]["from"] == "old.txt"
    changes = {f["path"]: f for f in g["changes"]}
    assert set(changes) == {"a.py", "b.md", "d.c"}
    assert changes["b.md"]["untracked"] and changes["d.c"]["conflict"]
    assert [r["kind"] for r in result["rows"]] == ["ctx", "del", "add", "note"]
    assert result["label"] == ["main ↑2", "detached", ""]
