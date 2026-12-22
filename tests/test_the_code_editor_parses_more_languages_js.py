# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P33: languages that parse, not just colour.

Vue, Svelte, Angular templates, SCSS and Sass, Less, Jinja and Liquid are
read by a real parser in the editor (folding, indent, sticky scroll and the
Design tab all walk the tree). C# keeps its stream mode, which colours it
correctly, because the one MIT C# grammar fails on ordinary C#; it and every
other brace language read by a stream mode fold by their braces. F#, Visual
Basic, Razor and XAML are named and coloured, and the status bar's picker
sets every language it lists.
Driven under node against the shipped bundle (`static/lib/codemirror/`) and
the editor's own `languageFor` / `languageNamed`.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SAMPLES = {
    "App.vue": '<template>\n  <div class="a" :x="y" @click="go">{{ msg }}<MyCard title="a" /></div>\n</template>\n'
               '<script setup>\nconst msg = 1\n</script>\n<style scoped>.a { color: red }</style>\n',
    "Page.svelte": '<script>\n  let n = 1;\n</script>\n<div class="a">\n  {#if n}<p>{n}</p>{/if}\n  <Card title="x" />\n</div>\n',
    "hero.component.html": '<div *ngIf="x" [class]="y" (click)="go()">{{ a | b }}</div>\n',
    "site.scss": '$c: red;\n.a {\n  color: $c;\n  &:hover { color: blue; }\n}\n',
    "site.sass": '.a\n  color: red\n',
    "site.less": '@c: red;\n.a {\n  color: @c;\n  .b { x: 1; }\n}\n',
    "page.j2": '{% for x in y %}<p>{{ x|e }}</p>{% endfor %}\n',
    "page.liquid": '{% for x in y %}<p>{{ x | upcase }}</p>{% endfor %}\n',
    "Shapes.cs": 'using System;\n\nnamespace Shapes\n{\n    public class Circle\n    {\n'
                 '        public double Area(double r)\n        {\n            return Math.PI * r * r;\n        }\n    }\n}\n',
}

SCRIPT = r"""
import * as cm from './cm.js';
import * as E from './codeEditor.js';
const SAMPLES = __SAMPLES__;
const out = { parsed: {}, named: {}, picked: {} };
for (const [path, text] of Object.entries(SAMPLES)) {
  const lang = E.languageFor(cm, path);
  const s = cm.state.EditorState.create({ doc: text, extensions: [lang.extension] });
  const tree = cm.language.ensureSyntaxTree(s, s.doc.length, 2000);
  let errors = 0, nodes = 0;
  tree.iterate({ enter: (n) => { nodes += 1; if (n.type.isError) errors += 1; } });
  // A real parser, not a stream mode: the tree has structure and folds.
  const folds = [];
  for (let i = 1; i <= s.doc.lines; i += 1) {
    const l = s.doc.line(i);
    if (cm.language.foldable(s, l.from, l.to)) folds.push(i);
  }
  out.parsed[path] = { name: lang.name, errors, nodes, folds: folds.length, top: tree.type.name };
}
for (const path of ['Prog.fs', 'Mod.vb', 'Index.cshtml', 'App.razor', 'MainWindow.xaml', 'View.axaml', 'App.csproj']) {
  out.named[path] = E.languageFor(cm, path).name;
}
const names = E.languageNames();
for (const n of ['Vue', 'Svelte', 'Angular', 'SCSS', 'Sass', 'Less', 'Jinja', 'Liquid', 'C#', 'F#', 'Visual Basic', 'Razor', 'XAML']) {
  const got = E.languageNamed(cm, n);
  out.picked[n] = { listed: names.includes(n), name: got.name, real: Array.isArray(got.extension) ? got.extension.length > 0 : true };
}
out.unknown = E.languageNamed(cm, 'Klingon').name;
// A brace inside a string does not fold; one in code does.
{
  const lang = E.languageFor(cm, 'a.cs');
  const s = cm.state.EditorState.create({ doc: 'var s = "{";\nif (x) {\n  y();\n}\n', extensions: [lang.extension] });
  cm.language.ensureSyntaxTree(s, s.doc.length, 2000);
  out.braceText = { stringBrace: !!cm.language.foldable(s, 0, s.doc.line(1).to),
                    codeBrace: !!cm.language.foldable(s, s.doc.line(2).from, s.doc.line(2).to) };
}
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("langs")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    for name in ("codeEditor.js", "codeFeel.js"):
        shutil.copy(JS / name, d / name)
    (d / "run.mjs").write_text(SCRIPT.replace("__SAMPLES__", json.dumps(SAMPLES)), encoding="utf-8")
    done = subprocess.run(["node", str(d / "run.mjs")], capture_output=True, text=True, timeout=120, cwd=d)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_each_new_language_is_read_by_a_parser_with_no_errors(result):
    want = {"App.vue": "Vue", "Page.svelte": "Svelte", "hero.component.html": "Angular",
            "site.scss": "SCSS", "site.sass": "Sass", "site.less": "Less", "page.j2": "Jinja",
            "page.liquid": "Liquid"}
    for path, name in want.items():
        got = result["parsed"][path]
        assert got["name"] == name, (path, got)
        assert got["errors"] == 0, (path, got)
        assert got["nodes"] > 6, (path, got)


def test_a_block_language_folds_where_a_stream_mode_could_not(result):
    for path in ("App.vue", "Page.svelte", "site.scss", "site.less"):
        assert result["parsed"][path]["folds"] >= 1, (path, result["parsed"][path])


def test_csharp_is_coloured_by_its_mode_and_folds_by_its_braces(result):
    got = result["parsed"]["Shapes.cs"]
    assert got["name"] == "C#" and got["errors"] == 0, got
    # namespace, class and method: three blocks, none of them in a string.
    assert got["folds"] == 3, got
    assert result["braceText"] == {"stringBrace": False, "codeBrace": True}


def test_fsharp_visual_basic_razor_and_xaml_are_named(result):
    assert result["named"] == {"Prog.fs": "F#", "Mod.vb": "Visual Basic", "Index.cshtml": "Razor",
                               "App.razor": "Razor", "MainWindow.xaml": "XAML", "View.axaml": "XAML",
                               "App.csproj": "XML"}


def test_the_picker_sets_every_language_it_lists(result):
    for name, got in result["picked"].items():
        assert got == {"listed": True, "name": name, "real": True}, (name, got)
    assert result["unknown"] == "Plain text"


def test_the_language_servers_for_the_newly_named_languages():
    from src.code_lsp import server_for
    want = {"a.swift": ("swift", "swift"), "a.dart": ("dart", "dart"), "a.fs": ("fsharp", "fsharp"),
            "a.fsx": ("fsharp", "fsharp"), "Index.cshtml": ("razor", "aspnetcorerazor"),
            "App.razor": ("razor", "aspnetcorerazor"), "MainWindow.xaml": ("xml", "xml"),
            "View.axaml": ("xml", "xml"), "App.csproj": ("xml", "xml")}
    for path, (sid, lang) in want.items():
        got = server_for(path)
        assert got is not None, path
        assert (got[0].id, got[1]) == (sid, lang), (path, got[0].id, got[1])
    from src.code_lsp import _BY_ID
    assert _BY_ID["swift"].commands[0] == ("sourcekit-lsp",)
    assert _BY_ID["dart"].commands[0] == ("dart", "language-server", "--protocol=lsp")
    assert _BY_ID["fsharp"].commands[0] == ("fsautocomplete",)
    assert _BY_ID["razor"].commands[0] == ("rzls",)
    assert _BY_ID["xml"].commands[0] == ("lemminx",)
