# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2489` — the documents editor's Visual view reads GitHub's tables, task
lists and strikethrough with CodeMirror's own parser, out of the rebuilt
bundle (`static/lib/codemirror/codemirror.min.js`, `cm.gfm`).

Driven under node against the real bundle and `static/js/mdLiveEditor.js`.
What is pinned, and why each is a defect if it breaks:

  * `docMarkdown` gives a parser that knows the three: a `Table`, a
    `TaskMarker` and a `Strikethrough` node come back for them;
  * struck words are drawn struck and their `~~` tucked away, except on the
    line the cursor is on, where they stay to be edited; `~~` inside code is
    code; a struck phrase keeps the bold inside it;
  * a task box is found at the start of any list item, nested or numbered,
    and nowhere else: not mid-sentence, not outside a list, not in code;
  * a table GitHub would split differently (a `|` inside backticks) is still
    drawn, because the Visual view draws what the Preview draws.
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
import * as L from './mdLiveEditor.js';
const out = {};
out.gfm = Object.keys(cm.gfm).sort();
const make = (doc, anchor = 0) => cm.state.EditorState.create({
  doc, selection: { anchor }, extensions: [L.docMarkdown(cm)] });
const names = (st) => {
  const seen = new Set();
  cm.language.ensureSyntaxTree(st, st.doc.length, 500).iterate({ enter(n) { seen.add(n.name); } });
  return seen;
};
const g = names(make('a | b\n--|--\n1 | 2\n\n- [ ] x\n\n~~gone~~'));
out.nodes = ['Table', 'TaskMarker', 'Strikethrough'].map((k) => g.has(k));

// Strikethrough: line 1 away from the cursor, line 2 under it.
const strikeDoc = 'say ~~gone~~ now\nkeep ~~this~~ open\nin `~~code~~` here\n~~a **b** c~~';
const sst = make(strikeDoc, strikeDoc.indexOf('this'));
const plan = L.markupPlan(cm, sst);
const txt = (r) => sst.doc.sliceString(r.from, r.to);
out.struck = plan.spans.filter((s) => s.cls === 'cm-md-strike').map(txt);
out.hidden = plan.hide.map(txt);
out.boldInStrike = plan.spans.filter((s) => s.cls === 'cm-md-strong').map(txt);

// Task boxes.
const taskDoc = ['- [ ] plain', '  - [x] nested', '1. [X] numbered', '- not [ ] a box',
  '[ ] no list', '```', '- [ ] fenced', '```', '* [ ] star'].join('\n');
const tst = make(taskDoc);
out.tasks = L.blockPlan(cm, tst).inline.filter((i) => i.kind === 'task')
  .map((i) => [tst.doc.lineAt(i.from).number, i.text, i.checked]);

// A table with a `|` inside backticks: drawn, as the Preview draws it.
const tab = make('| a | `b|c` |\n|---|---|\n| 1 | 2 |\n\nafter');
out.tables = L.blockPlan(cm, tab).blocks.map((b) => [b.kind, tab.doc.lineAt(b.from).number, tab.doc.lineAt(b.to).number]);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("mdgfm")
    shutil.copy(ROOT / "static/lib/codemirror/codemirror.min.js", d / "cm.js")
    shutil.copy(ROOT / "static/js/mdLiveEditor.js", d / "mdLiveEditor.js")
    shutil.copy(ROOT / "static/js/codeFeel.js", d / "codeFeel.js")
    src = (ROOT / "static/js/codeEditor.js").read_text(encoding="utf-8")
    (d / "codeEditor.js").write_text(
        src.replace("'/static/lib/codemirror/codemirror.min.js'", "'./cm.js'"), encoding="utf-8")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    proc = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_the_bundle_hands_over_githubs_three(result):
    assert result["gfm"] == ["Strikethrough", "Table", "TaskList"]


def test_the_parser_knows_tables_tasks_and_strikethrough(result):
    assert result["nodes"] == [True, True, True]


def test_struck_words_are_drawn_struck_and_their_marks_tucked_away(result):
    assert result["struck"] == ["~~gone~~", "~~this~~", "~~a **b** c~~"]
    # The marks of the line the cursor is on stay; code is never struck.
    assert result["hidden"].count("~~") == 4
    assert "~~this~~" in result["struck"]


def test_a_struck_phrase_keeps_its_bold(result):
    assert result["boldInStrike"] == ["**b**"]


def test_a_task_box_is_found_at_any_list_items_start_and_nowhere_else(result):
    assert result["tasks"] == [
        [1, "[ ]", False],
        [2, "[x]", True],
        [3, "[X]", True],
        [9, "[ ]", False],
    ]


def test_a_table_the_preview_draws_is_drawn(result):
    assert result["tables"] == [["table", 1, 3]]
