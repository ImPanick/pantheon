# SPDX-License-Identifier: AGPL-3.0-or-later
"""The language smarts pass in the editor (`code-ide` P39, `static/js/codeSmarts.js`),
`B2583`–`B2588`. The server's side is pinned in
`test_the_code_editor_reads_the_language_servers_smarts.py`; here, under node
against the real CodeMirror bundle, and in the window's source:

  * `B2583` inlay hints land at the server's place, once each, in order, and
    keep their padding;
  * `B2584` reference counts group by the line they sit over, with the
    line's indent, and say "1 reference" / "no references";
  * `B2585` semantic colouring leaves keywords, strings and comments to the
    highlighter and marks names by kind, with readonly, library and
    deprecated told apart; marks never overlap and stay in the line;
  * `B2586` the outline follows the cursor into the deepest symbol around
    it, and a Markdown file with no server still has its headings;
  * `B2587` the fix lightbulb's gutter; an edit takes a stale bulb away;
  * `B2588` the refactor preview shows each file before and after, and a
    refactor, or a fix that reaches another file, waits for Apply;
  * every one of them is a setting, on by default, in the dialog and the palette.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"


def _src(name):
    return (JS / name).read_text(encoding="utf-8")


SCRIPT = r"""
import * as cm from './cm.js';
import * as S from './codeSmarts.js';
import * as E from './codeEditor.js';
const out = {};
const doc = cm.state.Text.of(['class A:', '    def m(self, x):', '        y = 1', '        return y', '', 'z = "s"']);

out.hints = S.hintsAt(doc, [
  { position: { line: 2, character: 9 }, label: ': int', kind: 1, pad_left: false, pad_right: false },
  { position: { line: 1, character: 10 }, label: 'self:', kind: 2, pad_right: true },
  { position: { line: 2, character: 9 }, label: ': int', kind: 1 },
  { position: { line: 99, character: 0 }, label: 'gone', kind: 1 },
  { position: { line: 5, character: 1 }, label: '' },
]);

out.tokens = S.tokenMarks(doc, [
  [0, 6, 1, 'class', ['declaration']], [1, 8, 1, 'method', ['declaration']], [1, 10, 4, 'parameter', []],
  [1, 9, 5, 'variable', []], [2, 8, 1, 'variable', ['readonly']],
  [3, 8, 6, 'function', ['defaultLibrary', 'deprecated']], [3, 15, 99, 'variable', []],
  [5, 4, 3, 'string', []], [1, 4, 3, 'keyword', []], [40, 0, 1, 'class', []], [2, 8, 0, 'variable', []],
]).map((m) => [doc.sliceString(m.from, m.to), m.cls]);
out.classes = ['namespace', 'typeParameter', 'enumMember', 'event', 'operator', 'comment', 'number']
  .map((t) => S.tokenClass(t, []));

out.lens = S.lensLines(doc, [
  { name: 'A', position: { line: 0, character: 6 }, references: 3 },
  { name: 'm', position: { line: 1, character: 8 }, references: 1 },
  { name: 'n', position: { line: 1, character: 12 }, references: 0 },
  { name: 'q', position: { line: 2, character: 8 }, references: null },
]).map((r) => [r.line, r.indent, r.items.map((i) => `${i.name}:${i.label}:${i.at}`)]);

const t = 'ab\ncd\nef';
const r = (l1, c1, l2, c2) => ({ start: { line: l1, character: c1 }, end: { line: l2, character: c2 } });
out.applied = S.applyText(t, [{ range: r(1, 0, 1, 2), newText: 'XY' }, { range: r(0, 1, 0, 1), newText: '-' }, { range: r(2, 2, 2, 9), newText: '!' }]);
out.overlap = String(S.applyText(t, [{ range: r(0, 0, 0, 2), newText: '' }, { range: r(0, 1, 1, 0), newText: '' }]));
const files = S.previewFiles({ files: { 'b.py': [{ range: r(0, 0, 0, 1), newText: 'B' }], 'a.py': [{ range: r(0, 0, 0, 0), newText: '#' }, { range: r(1, 0, 1, 0), newText: '#' }], 'gone.py': [{}] } },
  { 'a.py': 'x\ny', 'b.py': 'b' });
out.preview = files.map((f) => [f.path, f.edits, f.after || f.error]);
out.summary = S.previewSummary(files);
out.wants = [
  S.wantsPreview({ kind: 'quickfix', files: { 'a.py': [] } }, 'a.py'),
  S.wantsPreview({ kind: 'quickfix', files: { 'b.py': [] } }, 'a.py'),
  S.wantsPreview({ kind: 'quickfix', files: { 'a.py': [], 'b.py': [] } }, 'a.py'),
  S.wantsPreview({ kind: 'refactor.extract', files: { 'a.py': [] } }, 'a.py'),
];

const pos = (l) => ({ start: { line: l, character: 0 } });
const span = (a, b) => ({ start: { line: a, character: 0 }, end: { line: b, character: 0 } });
const syms = [{ name: 'A', depth: 0, range: pos(0), span: span(0, 3) }, { name: 'm', depth: 1, range: pos(1), span: span(1, 3) },
  { name: 'B', depth: 0, range: pos(6), span: span(6, 8) }];
out.at = [0, 2, 3, 4, 7, 9].map((l) => S.symbolAt(syms, l));
out.atFlat = [0, 3, 6].map((l) => S.symbolAt([{ name: 'a', range: pos(1) }, { name: 'b', range: pos(4) }], l));
out.headings = S.headingSymbols('# One\ntext\n```\n# not one\n```\n## Two ##\n#nope').map((h) => `${h.depth}:${h.name}:${h.range.start.line}`);

// The fields map through edits; an edit takes the bulb away.
const k = S.kit(cm);
const ext = S.smartsExtensions(cm, { ask: async () => null, on: () => true });
let st = cm.state.EditorState.create({ doc: 'abc\ndef', extensions: ext });
const D = cm.view.Decoration;
st = st.update({ effects: [k.setTokens.of(D.set([D.mark({ class: 'cde-sem cde-sem-fn' }).range(4, 7)])),
  k.setBulb.of(cm.state.RangeSet.of([k.bulbMarker.range(4)]))] }).state;
const ranges = (set) => { const o = []; set.between(0, st.doc.length + 10, (f, to) => { o.push([f, to]); }); return o; };
out.beforeEdit = [ranges(st.field(k.tokenField)), st.field(k.bulbField).size];
st = st.update({ changes: { from: 0, insert: 'xx' } }).state;
out.afterEdit = [ranges(st.field(k.tokenField)), st.field(k.bulbField).size];
out.sameKit = S.kit(cm) === k;
out.refresh = S.refreshEffects(cm)[0].is(k.refresh);
out.defaults = ['inlay_hints', 'code_lens', 'semantic_colours', 'lightbulb', 'refactor_preview'].map((x) => E.DEFAULTS[x]);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    d = tmp_path_factory.mktemp("smarts")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    for name in ("codeSmarts.js", "codeLsp.js", "codeEditor.js", "codeFeel.js"):
        shutil.copy(JS / name, d / name)
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# ── B2583: inlay hints ───────────────────────────────────────────────────────

def test_inlay_hints_land_once_each_in_order(result):
    # line 1 col 10 -> offset 9 + 10; line 2 col 9 -> 9 + 20 + 9
    assert result["hints"] == [
        {"pos": 19, "label": "self:", "left": False, "right": True, "kind": "param"},
        {"pos": 38, "label": ": int", "left": False, "right": False, "kind": "type"}]


# ── B2585: semantic colouring ────────────────────────────────────────────────

def test_names_are_coloured_by_what_the_server_says_they_are(result):
    assert result["tokens"] == [
        ["A", "cde-sem cde-sem-type"],
        ["m", "cde-sem cde-sem-fn"],
        ["self", "cde-sem cde-sem-param"],       # the overlapping `variable` after it is dropped
        ["y", "cde-sem cde-sem-const"],          # readonly
        ["return", "cde-sem cde-sem-lib cde-sem-dep"],
        ["y", "cde-sem cde-sem-var"],            # held inside its line
    ]
    assert result["classes"] == ["cde-sem cde-sem-type", "cde-sem cde-sem-type", "cde-sem cde-sem-const",
                                 "cde-sem cde-sem-var", "", "", ""]


def test_every_tone_has_a_theme_colour():
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for tone in ("type", "fn", "lib", "param", "var", "const"):
        assert re.search(rf"\.cde-sem-{tone}, \.cde-sem-{tone} \* \{{ color: var\(--hl-", css), tone
    assert ".cde-sem-dep { text-decoration: line-through; }" in css


# ── B2584: reference counts ──────────────────────────────────────────────────

def test_reference_counts_group_by_line(result):
    assert result["lens"] == [
        [1, 0, ["A:3 references:6"]],
        [2, 4, ["m:1 reference:17", "n:no references:21"]],
    ]


# ── B2588: the refactor preview ──────────────────────────────────────────────

def test_the_preview_shows_each_file_after(result):
    assert result["applied"] == "a-b\nXY\nef!"
    assert result["overlap"] == "Error: The server’s edits overlap."
    assert result["preview"] == [["a.py", 2, "#x\n#y"], ["b.py", 1, "B"], ["gone.py", 1, "Could not be read."]]
    assert result["summary"] == "4 changes in 3 files"


def test_a_refactor_or_a_fix_elsewhere_waits_for_apply(result):
    assert result["wants"] == [False, True, True, True]


# ── B2586: the outline ───────────────────────────────────────────────────────

def test_the_outline_follows_the_cursor(result):
    assert result["at"] == [0, 1, 1, -1, 2, -1]
    assert result["atFlat"] == [-1, 0, 1]
    assert result["headings"] == ["0:One:0", "1:Two:5"]


# ── B2587: the fields ────────────────────────────────────────────────────────

def test_what_is_drawn_moves_with_the_text_and_a_stale_bulb_goes(result):
    assert result["beforeEdit"] == [[[4, 7]], 1]
    assert result["afterEdit"] == [[[6, 9]], 0]
    assert result["sameKit"] and result["refresh"]
    assert result["defaults"] == [True, True, True, True, True]


# ── the window wires it ──────────────────────────────────────────────────────

def test_the_window_wires_every_smart():
    w = _src("codeWindow.js")
    assert "import * as SM from './codeSmarts.js';" in w
    assert "SM.smartsExtensions(_cm, _lspBridge(doc))" in w
    # A setting change asks again; a server restart does too.
    assert "_refreshSmarts();" in w and "SMART_SETTINGS" in w
    for key, words in (("inlay_hints", "Inlay hints"), ("code_lens", "Reference counts"),
                       ("semantic_colours", "Colour names"), ("lightbulb", "A lightbulb"),
                       ("refactor_preview", "Preview a rename")):
        assert f"['{key}', '{words}" in w, key
        assert f"flip('{key}')" in w, key
    # The call and type hierarchy, as lists even of one.
    for words, action in (("Show calls made", "outgoing_calls"), ("Show supertypes", "supertypes"),
                          ("Show subtypes", "subtypes")):
        assert f"['{words}" in w and f"_lspAct(view, '{action}')" in w
    assert "outgoing_calls: 'calls made'" in w
    # The keys handed `{text, position}` to code that wanted an offset: F12 asked about NaN.
    assert "if (at && typeof at === 'object') at = LS.toOffset(view.state.doc, at.position);" in w
    # The outline is a side tab that follows the cursor; the preview is a tab with Apply.
    assert "_sideTab('outline', 'Outline'" in w and "if (!_win.outline.hidden) _outlineTick();" in w
    assert "kind: 'refactor', pseudo: true" in w and "_btn('Apply', () => _applyPreview(rdoc)" in w
    assert "changed since the preview, so nothing was applied" in w
    assert "if (_settings.refactor_preview) { await _previewEdit(got, label, 'Renamed'); return; }" in w
    assert re.search(r"const _pseudo = \(p\) => /\^\(preview\|timeline\|refactor\|design\|attempts\):/", w)   # `code-ide` P41: and the Attempts tab


def test_the_settings_are_saved_by_the_server():
    from routes import code_routes as R
    for key in ("inlay_hints", "code_lens", "semantic_colours", "lightbulb", "refactor_preview"):
        assert key in R.SETTING_SWITCHES and R.DEFAULT_SETTINGS[key] is True
