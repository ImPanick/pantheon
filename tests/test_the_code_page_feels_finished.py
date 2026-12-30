# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code page's feel pass (the owner, 2026-12-15: "IDE still feels clanky
and very basic"), `B2576`–`B2579`, `B2581`, `B2582`. Pinned:

  * `B2576` each kind of file has its own icon and tint, by whole name first
    (Dockerfile, lock files, .env), then a test file, then the ending; the
    tree and the tabs both draw it;
  * `B2577` the breadcrumbs: the file's folders, and the symbols around the
    cursor, from the syntax tree, for JavaScript, Python, Rust, JSON and
    Markdown; a press on a symbol goes to it;
  * `B2578` indent guides run on through blank lines, and brackets are
    coloured by depth, never counting one in a string, with a full parser
    or an older mode; both are settings, on by default, off for a large file;
  * `B2579` a file opened with one press of the tree is a preview tab, which
    the next one replaces; typing, saving or a second press keeps it, and one
    with unsaved text is never replaced;
  * `B2581` the message line sits in the status bar, so it no longer moves
    the editor; the bar shows the branch, the problems, the file's language
    server and its line endings;
  * `B2582` a file's timeline opens as a tab beside it, not a box over it;
  * motion happens only where the system allows it.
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


def _css():
    return (ROOT / "static" / "style.css").read_text(encoding="utf-8")


SCRIPT = r"""
import * as cm from './cm.js';
import * as F from './codeFeel.js';
import * as E from './codeEditor.js';
const out = {};
const st = (lang, doc) => {
  const s = cm.state.EditorState.create({ doc, extensions: [lang] });
  cm.language.ensureSyntaxTree(s, 1e9, 1e9);
  return s;
};
const at = (s, needle) => s.doc.toString().indexOf(needle);
const names = (chain) => chain.map((x) => `${x.kind}:${x.name}`);
const brackets = (s) => F.bracketDepths(cm, s, 0, s.doc.length).map((x) => s.doc.sliceString(x.from, x.from + 1) + x.depth).join(' ');

const js = st(cm.javascript(), 'class A {\n  m(x) {\n    return [1, {a: (2)}];\n  }\n}\nconst f = (a) => { g("(") }');
out.jsChain = names(F.symbolChain(cm, js, at(js, '(2)')));
out.jsArrow = names(F.symbolChain(cm, js, at(js, 'g(')));
out.jsBrackets = brackets(js);
const py = st(cm.python(), 'class A:\n  def m(self, x):\n    return [1, {"a": (2)}]  # (not one\n');
out.pyChain = names(F.symbolChain(cm, py, at(py, '(2)')));
out.pyBrackets = brackets(py);
const rs = st(cm.rust(), 'impl Foo {\n  fn bar(&self) { let v = vec![(1)]; }\n}');
out.rsChain = names(F.symbolChain(cm, rs, at(rs, '(1)')));
const json = st(cm.json(), '{"a": {"b": [1, 2]}}');
out.jsonChain = names(F.symbolChain(cm, json, at(json, '2]')));
const md = st(cm.markdown(), '# A\n\ntext\n\n## B\n\nmore\n\n# C\n\nx');
out.mdUnderB = names(F.symbolChain(cm, md, at(md, 'more')));
out.mdUnderC = names(F.symbolChain(cm, md, md.doc.length));
out.symFrom = F.symbolChain(cm, js, at(js, '(2)')).map((x) => x.from);
const sh = st(cm.language.StreamLanguage.define(cm.legacy.shell), 'f() { echo "(x)"; [ a ]; }');
out.shBrackets = brackets(sh);
out.depths = F.indentDepths(['a', '  b', '', '    c', '', 'd'], 4, 2);
out.tabDepths = F.indentDepths(['x', '\ty', '\t\tz', '\t  w'], 4, 4);
out.edgeDepths = F.indentDepths(['', '  a', ''], 4, 2, 2, 0);
out.icons = Object.fromEntries(['x.py', 'src/test_a.py', 'a.test.ts', 'Dockerfile', '.env.local', 'a.unknown', 'README.md',
  'yarn.lock', 'b.tsx', 'c.rs', 'd.json', 'run.sh', 'logo.png', 'db.sql', 'x.tar.gz', 'Makefile', 'LICENSE']
  .map((p) => [p, `${F.fileIcon(p).glyph}/${F.fileIcon(p).tone}`]));
out.glyphs = Object.keys(F.FILE_GLYPHS);
out.crumbs = F.pathCrumbs('src/app/main.py');
out.eol = [F.eolLabel('\r\n'), F.eolLabel('\n'), F.eolLabel(undefined)];
// The settings reach the editor, and a large file goes without them.
const big = cm.state.Text.of(Array.from({ length: 60000 }, () => 'x'));
out.defaults = [E.DEFAULTS.indent_guides, E.DEFAULTS.bracket_colours, E.DEFAULTS.preview_tabs];
out.large = [E.forSize({}, big).indent_guides, E.forSize({}, big).bracket_colours];
out.settled = E.settled({ indent_guides: false, bracket_colours: false, preview_tabs: false });
const on = E.buildExtensions(cm, { minimap: false, sticky_scroll: false }, [], {});
const s1 = cm.state.EditorState.create({ doc: 'a', extensions: on.extensions });
const s2 = s1.update({ effects: E.settingsEffects(cm, on.slots, { minimap: false, sticky_scroll: false, indent_guides: false, bracket_colours: false }) }).state;
out.slots = ['indent_guides', 'bracket_colours'].every((k) => !!on.slots[k]);
out.reconfigured = s2 !== s1;
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    d = tmp_path_factory.mktemp("feel")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    shutil.copy(JS / "codeFeel.js", d / "codeFeel.js")
    shutil.copy(JS / "codeEditor.js", d / "codeEditor.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


# ── B2576: icons ─────────────────────────────────────────────────────────────

def test_each_kind_of_file_has_its_own_icon(result):
    i = result["icons"]
    assert i["x.py"] == "fileCode/key"
    assert i["src/test_a.py"] == i["a.test.ts"] == "fileTest/str"
    assert i["Dockerfile"] == i["Makefile"] == "fileGear/bi"
    assert i[".env.local"] == i["yarn.lock"] == "fileLock/dim"
    assert i["README.md"] == "fileText/fn" and i["LICENSE"] == "fileText/dim"
    assert i["b.tsx"] == "fileCode/fn" and i["c.rs"] == "fileCode/bi"
    assert i["d.json"] == "fileData/num" and i["run.sh"] == "fileShell/str"
    assert i["logo.png"] == "fileImage/var" and i["db.sql"] == "fileDb/key"
    assert i["x.tar.gz"] == "fileArchive/dim"
    assert i["a.unknown"] == "file/dim"


def test_every_glyph_is_used_and_every_tone_has_a_colour(result):
    feel = _src("codeFeel.js")
    for g in result["glyphs"]:
        assert g == "file" or f"'{g}'" in feel, g
    css = _css()
    for tone in ("key", "fn", "str", "num", "bi", "var", "dim"):
        assert re.search(rf"svg\.cde-fi-{tone} \{{ color: var\(--", css), tone


def test_the_tree_and_the_tabs_draw_the_icon():
    w = _src("codeWindow.js")
    assert "Object.assign(SVG, FL.FILE_GLYPHS" in w
    assert "row.appendChild(_fileIcon(path));" in w
    assert "name.appendChild(_fileIcon(path, 14));" in w
    assert "_svg(open ? 'folderOpen' : 'folder', 15)" in w


# ── B2577: breadcrumbs ───────────────────────────────────────────────────────

def test_the_symbols_around_the_cursor(result):
    assert result["jsChain"] == ["class:A", "method:m", "key:a"]
    assert result["jsArrow"] == ["function:f"]
    assert result["pyChain"] == ["class:A", "function:m"]
    assert result["rsChain"] == ["class:Foo", "function:bar"]
    assert result["jsonChain"] == ["key:a", "key:b"]
    assert result["mdUnderB"] == ["heading:A", "heading:B"]
    assert result["mdUnderC"] == ["heading:C"]
    assert result["symFrom"] == sorted(result["symFrom"])   # outermost first


def test_the_files_place_as_crumbs(result):
    assert result["crumbs"] == [{"name": "src", "path": "src"}, {"name": "app", "path": "src/app"},
                                {"name": "main.py", "path": "src/app/main.py"}]


def test_the_breadcrumbs_are_drawn_and_go_somewhere():
    w = _src("codeWindow.js")
    assert "const crumbs = _el('nav', 'cde-crumbs');" in w
    body = w[w.index("function _paintCrumbs(g)"):w.index("function _drawTabs(g)")]
    assert "FL.symbolChain(_cm, view.state, view.state.selection.main.head)" in body
    assert "if (key === g.crumbKey) return;" in body   # not redrawn on every move
    assert "revealInTree(c.path)" in body and "selection: { anchor: x.from }" in body
    assert "if (g) _paintCrumbs(g);" in w   # follows the cursor with the status bar


# ── B2578: indent guides and brackets ───────────────────────────────────────

def test_indent_guides_run_on_through_blank_lines(result):
    assert result["depths"] == [0, 1, 1, 2, 0, 0]
    assert result["tabDepths"] == [0, 1, 2, 1]
    assert result["edgeDepths"] == [1, 1, 0]


def test_brackets_by_depth_and_never_in_a_string(result):
    assert result["jsBrackets"] == "{0 (1 )1 {1 [2 {3 (4 )4 }3 ]2 }1 }0 (0 )0 {0 (1 )1 }0"
    assert result["pyBrackets"] == "(0 )0 [0 {1 (2 )2 }1 ]0"
    assert result["shBrackets"] == "(0 )0 {0 [1 ]1 }0"


def test_both_are_settings_on_by_default_and_off_for_a_large_file(result):
    assert result["defaults"] == [True, True, True]
    assert result["large"] == [False, False]
    assert result["settled"]["indent_guides"] is False and result["settled"]["preview_tabs"] is False
    assert result["slots"] and result["reconfigured"]


def test_the_server_keeps_the_same_settings():
    from routes.code_routes import DEFAULT_SETTINGS, SETTING_SWITCHES, checked_settings
    for k in ("indent_guides", "bracket_colours", "preview_tabs"):
        assert k in SETTING_SWITCHES and DEFAULT_SETTINGS[k] is True
        assert checked_settings({k: False})[k] is False
    w = _src("codeWindow.js")
    for row in ("['indent_guides', 'Indent guides']", "['bracket_colours', 'Colour brackets by depth']", "['preview_tabs',"):
        assert row in w


# ── B2579: preview tabs ──────────────────────────────────────────────────────

def test_one_press_of_the_tree_opens_a_preview_tab():
    w = _src("codeWindow.js")
    assert "_activate(path, e.type, { peek: true })" in w
    assert "await _open(path, _focus, { peek: !!opts.peek });" in w
    peek = w[w.index("function _peekInto(gi, path)"):w.index("/** Opened another way")]
    assert "if (!_settings.preview_tabs)" in peek
    assert "!_dirty(old)" in peek   # unsaved text is never replaced
    assert "_dropDoc(was)" in peek


def test_typing_saving_or_a_second_press_keeps_it(tmp_path):
    w = _src("codeWindow.js")
    assert w.count("_pin(doc.path);   // `B2579`: a saved preview is kept") == 2
    assert "row.addEventListener('dblclick', () => _pin(path))" in w
    assert "name.addEventListener('dblclick', () => _pin(path))" in w
    assert ".cde-tab.is-peek .cde-tab-label { font-style: italic; }" in _css()
    node = shutil.which("node")
    if not node:
        pytest.skip("node is needed to drive the editor change callback")
    changed = "function _changed(doc, gi, u) {" + w.split("function _changed(doc, gi, u) {", 1)[1].split("\nfunction _paintDirty", 1)[0]
    script = r"""
const _sync={of:()=>({})}, remoteKey=Symbol('remote'), notTyped=Symbol('notTyped');
const _cm={state:{Transaction:{remote:remoteKey}}}, PD={kit:()=>({notTyped})};
const _settings={autosave:'off'}, _groups=[{}], _debug=null;
let pins=[], paints=[], local=0;
const _pin=p=>pins.push(p), _paintDirty=(d,{statusOnly=false}={})=>paints.push(statusOnly);
const clearTimeout=()=>{}, setTimeout=()=>0, _refreshPreviews=()=>{};
""" + changed + r"""
const result={};
for(const [name,sync,remote,event] of [['typing',false,false,'input'],['delete',false,false,'delete'],['move',false,false,'move'],['remote',true,true,''],['split',true,false,'input'],['takeTheirs',true,false,''],['format',false,false,'']]) {
 pins=[];paints=[];local=0;
 const tr={annotation:k=>k===_sync?sync:k===remoteKey?remote:false,isUserEvent:e=>e===event};
 _changed({path:'small.py',ed:[],live:{local:()=>local++}},0,{transactions:[tr],changes:{}});
 result[name]={pins:pins.length,statusOnly:paints[0],local};
}
console.log(JSON.stringify(result));
"""
    path = tmp_path / "editor-changed.cjs"
    path.write_text(script, encoding="utf-8")
    done = subprocess.run([node, str(path)], capture_output=True, text=True, timeout=20)
    assert done.returncode == 0, done.stderr
    result = json.loads(done.stdout)
    for name in ("typing", "delete", "move"):
        assert result[name] == {"pins": 1, "statusOnly": False, "local": 1}
    assert result["remote"] == {"pins": 0, "statusOnly": True, "local": 0}
    for name in ("split", "takeTheirs", "format"):
        assert result[name]["statusOnly"] is False


# ── B2581: the status bar ────────────────────────────────────────────────────

def test_the_message_line_sits_in_the_bar_and_moves_nothing():
    w = _src("codeWindow.js")
    build = w[w.index("function _build()"):w.index("function _toggleSide(")]
    assert "bar.appendChild(status);" in build
    assert "content.appendChild(status)" not in build
    css = _css()
    rule = css[css.index(".cde-bar .cde-status {"):]
    rule = rule[:rule.index("}")]
    assert "height: 24px" in rule and "white-space: nowrap" in rule
    # The dock still finds it by its class inside the window.
    assert "$('.cde-status', node)" in _src("cockpitWorkspace.js")


def test_the_bar_shows_branch_problems_server_and_endings():
    w = _src("codeWindow.js")
    for piece in ("cde-bar-branch", "cde-bar-problems", "cde-bar-server", "cde-bar-eol"):
        assert f"'{piece}" in w or f" {piece}'" in w, piece
    assert "onState: (st) => { _branch = branchLabel(st); _paintBranch(); }" in w
    assert "if (opts.onState) opts.onState(st);" in _src("codeScm.js")
    assert "_lspNames.set(e, s.name)" in w
    assert "FL.eolLabel(doc.eol)" in w


def test_line_endings_read_as_words(result):
    assert result["eol"] == ["CRLF", "LF", "LF"]


# ── B2582 and motion ─────────────────────────────────────────────────────────

def test_the_timeline_is_a_tab_not_a_box():
    w = _src("codeWindow.js")
    body = w[w.index("async function _showTimeline()"):w.index("async function _putBack(")]
    assert "_dialog(" not in body
    assert "kind: 'timeline', pseudo: true" in body and "_show(_focus, key)" in body
    assert "Put this version back" in body and "_putBack(" in body
    assert "if (doc.mv) { doc.mv.destroy(); doc.mv = null; }" in w   # closed with its tab
    assert "const _pseudo = (p) =>" in w and "!_pseudo(p)" in w   # never saved as an open file


def test_motion_only_where_the_system_allows_it():
    css = _css()
    start = css.index("/* The feel pass")
    block = css[start:css.index("@keyframes cde-fade-in", start)]
    motion = block[block.index("@media (prefers-reduced-motion: no-preference)"):]
    assert "animation: cde-slide-in" in motion and "transition:" in motion
    before = block[:block.index("@media (prefers-reduced-motion: no-preference)")]
    assert "animation" not in before and "transition" not in before
    # No colour of its own: every colour is one of the theme's variables.
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b|rgba?\(", block)
