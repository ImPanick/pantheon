# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2325` (`code-ide` P6) — the editor's side of the language servers
(`static/js/codeLsp.js`), driven under node against the real CodeMirror
bundle. Pinned:

  * positions go both ways in UTF-16 units, as LSP and CodeMirror both count
    (an emoji is two), and a place past a line's end stays on that line;
  * a server's diagnostics become underlines with their severity and source;
  * a server's edits become one change set in order, and overlapping edits
    are refused rather than half applied;
  * completion asks the server with the cursor's place and offers its items,
    in the server's own order, replacing the word typed so far; an item with
    its own edit replaces exactly that range;
  * hover Markdown is split into code and prose (drawn as text, never HTML);
  * a signature's active parameter is found inside its label;
  * the Problems list puts files with errors first and each file's problems
    by severity then line, and counts them in words.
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
import * as L from './codeLsp.js';
const out = {};
const doc = cm.state.Text.of(['a = "😀x"', 'second line']);
out.pos = [L.toPosition(doc, 0), L.toPosition(doc, 7), L.toPosition(doc, 10)];
out.off = [L.toOffset(doc, { line: 0, character: 7 }), L.toOffset(doc, { line: 1, character: 99 }),
           L.toOffset(doc, { line: 9, character: 0 })];
out.diags = L.diagnosticsFor(doc, [
  { range: { start: { line: 0, character: 4 }, end: { line: 0, character: 8 } }, severity: 'error',
    message: 'bad', source: 'pyright', code: 'reportX' },
  { range: { start: { line: 1, character: 0 }, end: { line: 1, character: 6 } }, severity: 'warning', message: 'meh' },
]);
const d2 = cm.state.Text.of(['alpha beta', 'gamma']);
const ch = L.changesFor(d2, [
  { range: { start: { line: 1, character: 0 }, end: { line: 1, character: 5 } }, newText: 'GAMMA' },
  { range: { start: { line: 0, character: 0 }, end: { line: 0, character: 5 } }, newText: 'ALPHA' },
]);
out.changes = ch;
out.applied = cm.state.EditorState.create({ doc: d2 }).update({ changes: ch }).state.doc.toString();
try {
  L.changesFor(d2, [
    { range: { start: { line: 0, character: 0 }, end: { line: 0, character: 6 } }, newText: 'x' },
    { range: { start: { line: 0, character: 3 }, end: { line: 0, character: 8 } }, newText: 'y' },
  ]);
  out.overlap = 'applied';
} catch (e) { out.overlap = e.message; }

// Completion through the extension, with a bridge that records what it is asked.
const asked = [];
const bridge = {
  ask: async (action, body) => { asked.push([action, body.position]); return { server: 'fake', items: [
    { label: 'zeta', kind: 'function', sort: '2' },
    { label: 'printer', kind: 'variable', sort: '1', detail: 'int' },
    { label: 'pr_edit', kind: 'method', edit: { range: { start: { line: 0, character: 0 }, end: { line: 0, character: 2 } }, newText: 'self.pr_edit' } },
  ] }; },
  sync: async () => ({ server: 'fake', diagnostics: [] }),
};
let st = cm.state.EditorState.create({ doc: 'pr', selection: { anchor: 2 }, extensions: L.lspExtensions(cm, bridge) });
const sources = st.languageDataAt('autocomplete', 2);
const ctx = new cm.autocomplete.CompletionContext(st, 2, true);
const res = await sources[0](ctx);
out.asked = asked;
out.completion = { from: res.from, labels: res.options.map((o) => o.label), types: res.options.map((o) => o.type) };
const editOpt = res.options.find((o) => o.label === 'pr_edit');
const view = { state: st, dispatch(spec) { this.state = this.state.update(spec).state; } };
editOpt.apply(view, editOpt, 0, 2);
out.applyEdit = view.state.doc.toString();
// Not asked mid-nothing: no word and no dot, not explicit.
const st2 = cm.state.EditorState.create({ doc: 'x = ', selection: { anchor: 4 }, extensions: L.lspExtensions(cm, bridge) });
out.quiet = await st2.languageDataAt('autocomplete', 4)[0](new cm.autocomplete.CompletionContext(st2, 4, false));

out.md = L.markdownBlocks('```python\nx: int\n```\nThe \\*count\\* of <b>things</b>.');
out.sig = [L.signatureParts({ label: 'f(a: int, b: str)', parameters: ['a: int', 'b: str'] }, 1),
           L.signatureParts({ label: 'g()', parameters: [] }, 0)];
const files = {
  'b.py': [{ severity: 'warning', message: 'w', range: { start: { line: 4, character: 0 } } }],
  'a.py': [{ severity: 'warning', message: 'w2', range: { start: { line: 1, character: 2 } } },
           { severity: 'error', message: 'e1', range: { start: { line: 9, character: 0 } }, source: 'pyright' }],
  'c.py': [],
};
out.rows = L.problemRows(files).map((r) => r.kind === 'file' ? `F ${r.path} ${r.errors}/${r.warnings}`
  : `${r.severity} ${r.path}:${r.line}:${r.column} ${r.message}`);
out.count = [L.problemCount(files), L.problemCount({})];
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-lsp-js")
    shutil.copy(ROOT / "static" / "js" / "codeLsp.js", d / "codeLsp.js")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_positions_count_utf16_units_both_ways(result):
    # 'a = "😀x"': the emoji is two units, so x is at 7 and the closing quote at 8.
    assert result["pos"] == [{"line": 0, "character": 0}, {"line": 0, "character": 7},
                             {"line": 1, "character": 0}]
    # A place past a line's end stays on the line; past the last line, on the last.
    assert result["off"] == [7, 21, 10]


def test_diagnostics_become_underlines_with_their_source(result):
    d = result["diags"]
    assert (d[0]["from"], d[0]["to"], d[0]["severity"], d[0]["message"]) == (4, 8, "error", "bad")
    assert d[0]["source"] == "pyright reportX"
    assert d[1]["severity"] == "warning" and d[1]["from"] == 10


def test_edits_apply_in_order_and_overlaps_are_refused(result):
    assert [c["from"] for c in result["changes"]] == [0, 11]
    assert result["applied"] == "ALPHA beta\nGAMMA"
    assert result["overlap"] == "The server’s edits overlap."


def test_completion_asks_at_the_cursor_and_keeps_the_servers_order(result):
    assert result["asked"] == [["completion", {"line": 0, "character": 2}]]
    c = result["completion"]
    assert c["from"] == 0
    assert c["labels"][:2] == ["printer", "zeta"]
    assert set(c["types"]) >= {"variable", "function", "method"}
    assert result["applyEdit"] == "self.pr_edit"
    assert result["quiet"] is None


def test_hover_markdown_is_code_and_text_never_html(result):
    md = result["md"]
    assert md[0] == {"code": True, "lang": "python", "text": "x: int"}
    assert md[1] == {"code": False, "text": "The *count* of <b>things</b>."}


def test_the_active_parameter_is_found_in_the_label(result):
    assert result["sig"][0] == ["f(a: int, ", "b: str", ")"]
    assert result["sig"][1] == ["g()", "", ""]


def test_the_problems_list_and_its_count(result):
    assert result["rows"] == [
        "F a.py 1/1", "error a.py:10:1 e1", "warning a.py:2:3 w2",
        "F b.py 0/1", "warning b.py:5:1 w",
    ]
    assert result["count"][0] == {"errors": 1, "warnings": 2, "label": "1 error, 2 warnings"}
    assert result["count"][1]["label"] == ""
