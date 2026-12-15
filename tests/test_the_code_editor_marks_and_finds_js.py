# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P2 (`B2321`) — the Code window's editor (`static/js/codeEditor.js`)
against the real CodeMirror 6 bundle (`static/lib/codemirror/codemirror.min.js`).

Driven under node, not read: both files are copied beside a script that
imports them and drives `EditorState`s, which need no page. What is pinned,
and why each is a defect if it breaks:

  * a line and column, as a person or a model says them, become the right
    offsets — and a stale line number marks the nearest real text instead of
    throwing, because Apollo points at code a step behind the person typing;
  * Apollo's marks follow the text as it is edited above them, replace a mark
    of the same id, and go when cleared — one by id or all;
  * every setting the server stores reconfigures an editor in place (the
    window changes settings on open files without rebuilding them);
  * a file's language is chosen by its name, including files known only by
    name (`Dockerfile`), and anything unknown is plain text, never an error;
  * sticky scroll names the blocks the cursor is inside, outermost first;
  * quick open ranks the file whose name matches above one whose folders do;
  * replace in files replaces literally unless asked for a pattern, honours
    smart case, and counts what it changed.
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
const out = {};
const text = ['def f(x):', '    if x:', '        return 1', '    return 2'].join('\n');
const doc = cm.state.Text.of(text.split('\n'));
out.offsets = E.rangesToOffsets(doc, [{ line: 2 }, { line: 3, col: 9, endCol: 15 }, { line: 99 },
  { from: 9, to: 2 }, { line: 1, col: 5, endLine: 2, endCol: 7 }, null, 'x', {}]);

out.languages = ['src/main.py', 'Dockerfile', 'pyproject.toml', 'app.tsx', 'notes.weird', '.env.local', 'Makefile']
  .map((p) => E.languageFor(cm, p).name);

const py = E.languageFor(cm, 'x.py').extension;
const built = E.buildExtensions(cm, { keymap: 'vim', minimap: false, sticky_scroll: false }, py, {});
let st = cm.state.EditorState.create({ doc: text, extensions: built.extensions });
const { add, clear } = E.markField(cm);
st = st.update({ effects: add.of({ id: 'a', note: 'look', ranges: E.rangesToOffsets(st.doc, [{ line: 3 }]) }) }).state;
st = st.update({ effects: add.of({ id: 'b', note: '', ranges: E.rangesToOffsets(st.doc, [{ line: 1, col: 5, endCol: 6 }]) }) }).state;
out.marked = E.marksIn(cm, st).map((m) => [m.id, m.ranges]);
st = st.update({ changes: { from: 0, insert: '# a comment\n' } }).state;
out.followed = E.marksIn(cm, st).find((m) => m.id === 'a').ranges[0];
out.followedText = st.doc.sliceString(out.followed.from, out.followed.to);
st = st.update({ effects: add.of({ id: 'a', note: '', ranges: [{ from: 0, to: 1 }] }) }).state;
out.replacedSameId = E.marksIn(cm, st).filter((m) => m.id === 'a').length;
st = st.update({ effects: clear.of('b') }).state;
out.afterClearB = E.marksIn(cm, st).map((m) => m.id);
st = st.update({ effects: clear.of(null) }).state;
out.afterClearAll = E.marksIn(cm, st).length;

// Every setting reconfigures in place.
st = st.update({ effects: E.settingsEffects(cm, built.slots, {
  keymap: 'emacs', word_wrap: true, minimap: true, sticky_scroll: true, line_numbers: false,
  indent_with_tabs: true, tab_size: 2, bracket_matching: false, close_brackets: false,
  highlight_active_line: false, fold_gutter: false, whitespace: 'all', font_size: 20 }) }).state;
out.tabSize = st.tabSize;
out.indentUnit = st.facet(cm.language.indentUnit);
out.settled = E.settled({ font_size: 99, tab_size: 0, word_wrap: 'yes', keymap: 'vim', colour: 'red' });

cm.language.ensureSyntaxTree(st, st.doc.length, 5000);
out.sticky = E.enclosingHeaders(cm, st, st.doc.line(4).from).map((h) => h.text);
out.cursor = E.cursorLabel(st.update({ selection: { anchor: 14, head: 18 } }).state);

out.rank = E.fuzzyRank('cw', ['static/css/widgets.css', 'static/js/codeWindow.js', 'docs/readme.md']);
out.none = E.fuzzyScore('zzz', 'static/js/codeWindow.js');
out.literal = E.replaceAllIn('a.b a.b axb', 'a.b', '$&!', {});
out.pattern = E.replaceAllIn('foo(1) Foo(2) foo(3)', 'foo\\((\\d)\\)', 'bar[$1]', { regex: true, caseMode: 'sensitive' });
out.smartLower = E.replaceAllIn('Foo foo', 'foo', 'x', {}).count;
out.smartUpper = E.replaceAllIn('Foo foo', 'Foo', 'x', {}).count;
out.badPattern = E.searchPattern('(', { regex: true });
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-editor")
    shutil.copy(ROOT / "static" / "js" / "codeEditor.js", d / "codeEditor.js")
    shutil.copy(ROOT / "static" / "js" / "codeFeel.js", d / "codeFeel.js")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_lines_and_columns_become_offsets_and_stale_ones_are_clamped(result):
    assert result["offsets"] == [
        {"from": 2, "to": 9},     # from/to given backwards, put the right way round
        {"from": 4, "to": 16},    # line 1 col 5 to line 2 col 7
        {"from": 10, "to": 19},   # line 2, whole
        {"from": 28, "to": 34},   # line 3, columns 9 to 15
        {"from": 37, "to": 49},   # line 99 is the last line
    ]


def test_a_file_language_comes_from_its_name_and_unknown_is_plain_text(result):
    assert result["languages"] == ["Python", "Dockerfile", "TOML", "TypeScript JSX", "Plain text",
                                   "Shell", "Plain text"]


def test_apollos_marks_follow_the_text_and_clear(result):
    assert [m[0] for m in result["marked"]] == ["a", "b"]
    assert result["followedText"] == "        return 1"
    assert result["replacedSameId"] == 1
    assert result["afterClearB"] == ["a"]
    assert result["afterClearAll"] == 0


def test_every_setting_reconfigures_an_editor_in_place(result):
    assert result["tabSize"] == 2
    assert result["indentUnit"] == "\t"
    s = result["settled"]
    assert s["font_size"] == 32 and s["tab_size"] == 1 and s["word_wrap"] is False
    assert s["keymap"] == "vim" and "colour" not in s


def test_sticky_scroll_names_the_enclosing_blocks_outermost_first(result):
    assert result["sticky"] == ["def f(x):", "    if x:"]
    assert result["cursor"] == "Ln 2, Col 7 · 4 selected"   # under the comment added above


def test_quick_open_and_replace(result):
    assert result["rank"][0] == "static/js/codeWindow.js"
    assert "docs/readme.md" not in result["rank"]
    assert result["none"] == -1
    assert result["literal"] == {"text": "$&! $&! axb", "count": 2}
    assert result["pattern"] == {"text": "bar[1] Foo(2) bar[3]", "count": 2}
    assert result["smartLower"] == 2 and result["smartUpper"] == 1
    assert result["badPattern"] is None
