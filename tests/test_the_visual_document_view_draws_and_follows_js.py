# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2479`, `B2480` — the Visual view of a markdown document
(`static/js/mdLiveEditor.js`) against the real CodeMirror 6 bundle.

Driven under node, not read: the module and the bundle are copied beside a
script that drives `EditorState`s, which need no page. What is pinned, and why
each is a defect if it breaks:

  * the text is never converted: what the editor hands back is the stored
    text, byte for byte, and an outside write moves only what changed;
  * tables, `$$` formulas, Mermaid fences and picture lines are found as
    blocks; `$E=mc^2$` and task boxes inline; `$5 and $6` is money, and
    nothing inside code (a fenced block, an inline span) is read;
  * a block or formula the cursor is on is shown as its text, so it can be
    edited; a task box the cursor is inside the brackets of, likewise;
  * a formula owns its characters, so a `*` inside `$a*b*c$` never gets a
    second replace over it (CodeMirror throws on two);
  * ticking a box writes one character, the one inside the brackets;
  * the toolbar's `ta.selectionStart = a; ta.selectionEnd = b` reaches the
    Visual editor (it used to stop at the hidden textarea), and nothing
    reaches it while the Visual view is closed.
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
const text = [
  '# Title', '', 'Energy $E=mc^2$ costs $5 and $6.', '',
  '| a | `b|c` |', '|---|:-:|', '| 1 | 2 |', '', 'after',
  '$$', 'x^2', '$$', '',
  '```mermaid', 'graph TD; A-->B', '```', '',
  '```', '| x |', '|---|', '$a$', '- [ ] fenced', '```',
  '![cat](/api/c.png)', '- [ ] todo', '1. [x] done', 'say `- [ ] code` and `$b$`',
  'Product $a*b*c$ here.', 'tail costs 3$x$'].join('\n');
const make = (anchor, head) => cm.state.EditorState.create({
  doc: text, selection: { anchor, head: head ?? anchor }, extensions: [L.docMarkdown(cm)] });
const lineOf = (st, pos) => st.doc.lineAt(pos).number;

let st = make(0);
const plan = L.blockPlan(cm, st);
out.blocks = plan.blocks.map((b) => [b.kind, lineOf(st, b.from), lineOf(st, b.to), b.open]);
out.inline = plan.inline.map((i) => [i.kind, i.text, lineOf(st, i.from), i.open, i.checked ?? null]);

// The cursor on the table's `---` row opens the table and nothing else.
const onTable = make(st.doc.line(6).from + 1);
out.openOnTable = L.blockPlan(cm, onTable).blocks.map((b) => [b.kind, b.open]);
// A selection that runs into the formula block opens it too.
const intoMath = make(st.doc.line(9).from, st.doc.line(10).from + 1);
out.openOnMath = L.blockPlan(cm, intoMath).blocks.filter((b) => b.open).map((b) => b.kind);
// The cursor on the line of `$E=mc^2$` shows the formula as text.
const onFormula = make(st.doc.line(3).from);
out.formulaOpen = L.blockPlan(cm, onFormula).inline.filter((i) => i.kind === 'math-inline').map((i) => i.open);
// A cursor inside `[ ]` shows the brackets; beside the box it stays a box.
const box = L.blockPlan(cm, st).inline.find((i) => i.kind === 'task');
out.boxInside = L.blockPlan(cm, make(box.from + 1)).inline.find((i) => i.kind === 'task').open;
out.boxBeside = L.blockPlan(cm, make(box.to + 1)).inline.find((i) => i.kind === 'task').open;

// Every decoration the field draws, with no two replaces over one character.
const hook = L.liveBlocks(() => {});
const field = L.livePreview(cm, { blocks: hook });
const fst = cm.state.EditorState.create({ doc: text, extensions: [L.docMarkdown(cm), field] });
const reps = [];
fst.field(field).between(0, fst.doc.length, (from, to, d) => { if (d.spec.widget || (to > from && !d.spec.class && !d.spec.attributes)) reps.push([from, to]); });
reps.sort((a, b) => a[0] - b[0]);
out.replaces = reps.length;
out.overlap = reps.some((r, i) => i > 0 && r[0] < reps[i - 1][1]);
// A formula with `*` in it, on its own: the emphasis the parser finds there
// must not be tucked away under the formula's widget.
const small = cm.state.EditorState.create({ doc: 'one\nProduct $a*b*c$ here.\ntail', extensions: [L.docMarkdown(cm), field] });
const smallReps = [];
small.field(field).between(0, small.doc.length, (from, to, d) => { if (d.spec.widget || (to > from && !d.spec.class && !d.spec.attributes)) smallReps.push([from, to]); });
smallReps.sort((a, b) => a[0] - b[0]);
out.smallReps = smallReps;
out.drawnKinds = [];
fst.field(field).between(0, fst.doc.length, (f, t, d) => { if (d.spec.widget) out.drawnKinds.push(d.spec.widget.kind || 'box'); });

// Ticking a box writes one character.
const view = { state: cm.state.EditorState.create({ doc: '- [ ] a\n- [x] b' }),
  dispatch(spec) { this.state = this.state.update(spec).state; } };
out.tick = L.toggleTask(view, 2);
out.afterTick = view.state.doc.toString();
L.toggleTask(view, 10);
out.afterUntick = view.state.doc.toString();
out.notABox = L.toggleTask(view, 0);

// The stored text comes back as it went in; an outside write moves the least.
out.minimal = L.minimalChange('one\ntwo\nthree', 'one\nTWO\nthree');
out.same = L.minimalChange('a\r\nb', 'a\r\nb');

// The textarea's selection, set one end at a time, reaches the editor.
class Area {
  constructor() { this._v = ''; this._s = 0; this._e = 0; this.events = []; }
  get value() { return this._v; } set value(v) { this._v = String(v); this._s = this._e = this._v.length; }
  get selectionStart() { return this._s; } set selectionStart(v) { this._s = v; if (this._e < v) this._e = v; }
  get selectionEnd() { return this._e; } set selectionEnd(v) { this._e = v; if (this._s > v) this._s = v; }
  setSelectionRange(a, b) { this._s = a; this._e = b; }
  focus() {}
  dispatchEvent(e) { this.events.push(e.type); }
}
const ta = new Area();
ta.value = 'hello world';
const seen = [];
let on = true;
const live = { setText: (t) => seen.push(['text', t]), select: (a, h) => seen.push(['select', a, h]), focus() {} };
const mirror = L.mirrorTextarea(ta, live, { isOn: () => on, proto: Area.prototype });
ta.selectionStart = 6;
ta.selectionEnd = 11;
out.selected = seen.filter((x) => x[0] === 'select').pop();
on = false;
seen.length = 0;
ta.selectionStart = 0;
ta.selectionEnd = 5;
out.whileClosed = seen.length;
out.areaSelection = [ta.selectionStart, ta.selectionEnd];
on = true;
seen.length = 0;
mirror.selectionFromEditor(3, 1);
out.echoed = seen.length;
out.fromEditorSel = [ta.selectionStart, ta.selectionEnd];
mirror.unhook();
ta.selectionStart = 2;
out.afterUnhook = seen.length;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("mdlive")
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


def test_blocks_are_found_and_code_is_never_read(result):
    assert result["blocks"] == [
        ["table", 5, 7, False],
        ["math", 10, 12, False],
        ["mermaid", 14, 16, False],
        ["image", 24, 24, False],
    ]


def test_formulas_and_boxes_are_found_inline_and_money_is_not_a_formula(result):
    assert result["inline"] == [
        ["math-inline", "E=mc^2", 3, False, None],
        ["task", "[ ]", 25, False, False],
        ["task", "[x]", 26, False, True],
        ["math-inline", "a*b*c", 28, False, None],
    ]


def test_what_the_cursor_reaches_is_shown_as_its_text(result):
    assert result["openOnTable"] == [["table", True], ["math", False], ["mermaid", False], ["image", False]]
    assert result["openOnMath"] == ["math"]
    assert result["formulaOpen"] == [True, False]
    assert result["boxInside"] is True
    assert result["boxBeside"] is False


def test_a_formula_owns_its_characters(result):
    assert result["overlap"] is False
    assert result["smallReps"] == [[12, 19]]
    assert sorted(result["drawnKinds"]) == sorted(
        ["table", "math", "mermaid", "image", "math-inline", "math-inline", "box", "box"])


def test_ticking_a_box_writes_the_one_character_inside_it(result):
    assert result["tick"] is True
    assert result["afterTick"] == "- [x] a\n- [x] b"
    assert result["afterUntick"] == "- [x] a\n- [ ] b"
    assert result["notABox"] is False


def test_the_text_is_never_converted(result):
    assert result["minimal"] == {"from": 4, "to": 7, "insert": "TWO"}
    assert result["same"] is None


def test_the_toolbars_selection_reaches_the_visual_editor(result):
    assert result["selected"] == ["select", 6, 11]
    assert result["whileClosed"] == 0
    assert result["areaSelection"] == [0, 5]
    assert result["echoed"] == 0
    assert result["fromEditorSel"] == [1, 3]
    assert result["afterUnhook"] == 0
