# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P32: the web designer edits the file, nothing else.

The rule (plan § 13): the file is the source of truth. Every drop, property
change and delete in the Design tab is an ordinary change to the editor's
text. Driven under node against the real CodeMirror bundle and the editor's
real HTML language (`static/js/codeDesignModel.js`), with each change applied
to a real editor state and the resulting text checked.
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

PAGE = """<!doctype html>
<html>
<head><title>Shop</title></head>
<body>
  <main class="wrap">
    <h1 id="top">Hello</h1>
    <p>Some <b>bold</b> words.</p>
    <img src="a.png" alt="A">
  </main>
</body>
</html>
"""

SCRIPT = r"""
import * as cm from './cm.js';
import * as E from './codeEditor.js';
import * as D from './codeDesignModel.js';
const PAGE = __PAGE__;
const make = (text, path = 'page.html') => cm.state.EditorState.create({
  doc: text, extensions: [E.languageFor(cm, path).extension] });
const apply = (state, changes) => state.update({ changes }).state;
const find = (state, tag) => D.elements(cm, state).find((e) => e.tag === tag);
const out = {};
let s = make(PAGE);

out.tags = D.elements(cm, s).map((e) => e.tag);
const h1 = find(s, 'h1');
out.h1 = { attr: D.attr(h1, 'id'), text: D.textOf(s, h1), at: D.elementAt(cm, s, h1.innerFrom + 1).tag,
           from: D.elementFrom(cm, s, h1.from).tag };
out.pText = D.textOf(s, find(s, 'p'));                 // holds an element: not text-only

// Properties: an attribute added, changed and taken off; a style property.
let t = apply(s, D.setAttr(find(s, 'h1'), 'class', 'title'));
out.addClass = t.doc.line(6).text;
t = apply(t, D.setAttr(find(t, 'h1'), 'id', 'head "one"'));
out.changeId = t.doc.line(6).text;
t = apply(t, D.setAttr(find(t, 'h1'), 'class', null));
out.dropClass = t.doc.line(6).text;
t = apply(t, D.setStyle(find(t, 'h1'), 'color', 'red'));
t = apply(t, D.setStyle(find(t, 'h1'), 'font-size', '32px'));
t = apply(t, D.setStyle(find(t, 'h1'), 'color', ''));
out.style = t.doc.line(6).text;
out.unsafeAttr = D.setAttr(find(t, 'h1'), 'onclick', 'x()');
t = apply(t, D.setText(t, find(t, 'h1'), 'Hi <you> & me'));
out.text = t.doc.line(6).text;

// A drop: inside the main element at its end, before the heading, after the image.
const card = D.paletteItem('card').html;
let put = D.insert(s, find(s, 'main'), 'inside', card);
let u = apply(s, put.changes);
out.inside = u.doc.toString().split('\n').slice(4, 14);
out.insideAnchor = u.doc.sliceString(put.anchor, put.anchor + 8);
put = D.insert(s, find(s, 'h1'), 'before', '<p>Lead</p>');
out.before = apply(s, put.changes).doc.toString().split('\n').slice(4, 7);
put = D.insert(s, find(s, 'img'), 'inside', '<p>After</p>');   // void: goes beside
out.voidInside = apply(s, put.changes).doc.toString().split('\n').slice(7, 10);

// Remove and move.
out.removed = apply(s, D.remove(s, find(s, 'p'))).doc.toString().split('\n').slice(4, 8);
const mv = D.move(cm, s, find(s, 'img'), find(s, 'h1'), 'before');
out.moved = apply(s, mv.changes).doc.toString().split('\n').slice(4, 9);
out.intoItself = D.move(cm, s, find(s, 'main'), find(s, 'h1'), 'inside');

// The canvas: every element marked by where it starts, at the same offsets.
const html = D.canvasHtml(cm, s, 'page.html');
const marks = [...html.matchAll(/data-pd="(\d+)"/g)].map((m) => +m[1]);
out.marks = marks.length;
out.marksAreStarts = marks.every((n) => s.doc.sliceString(n, n + 1) === '<');
out.h1Marked = html.includes(`<h1 data-pd="${find(s, 'h1').from}" id="top">`);

// Vue and Svelte: the template, without the component's script.
const vue = make('<template>\n  <div class="x"><p>{{ msg }}</p></div>\n</template>\n<script>\nexport default { data: () => ({ msg: 1 }) }\n</script>\n<style>.x { color: red }</style>\n', 'A.vue');
const vh = D.canvasHtml(cm, vue, 'A.vue');
out.vue = { hasDiv: /<div data-pd="\d+" class="x">/.test(vh), script: vh.includes('export default'), style: vh.includes('.x { color: red }') };
const sv = make('<script>\n  let n = 1;\n</script>\n<button on:click={() => n++}>Count {n}</button>\n', 'B.svelte');
const sh = D.canvasHtml(cm, sv, 'B.svelte');
out.svelte = { button: /<button data-pd="\d+"/.test(sh), script: sh.includes('let n = 1') };

out.tokens = D.projectTokens({ 'site.css': ':root { --brand: #3b82f6; --gap: 12px; --font: Inter; }',
  'tailwind.config.js': "module.exports = { theme: { extend: { colors: { ink: '#111827' } } } }" });
out.designable = ['a.html', 'b.vue', 'c.svelte', 'd.py', 'e.jsx', 'f.tsx', 'g.ts'].map(D.designable);
out.twSizes = D.projectTokens({ 'tailwind.config.js': "module.exports = { theme: { spacing: { '18': '4.5rem' } } }" }).sizes;

// JSX: read off the JavaScript tree, written back as JSX, drawn as its markup.
const JSX = `import React from 'react';
import './App.css';
export default function App({ items, name }) {
  return (
    <main className="wrap" style={{ padding: 16, backgroundColor: 'red' }}>
      <h1 id="top">Hello</h1>
      <Card title="x" onClick={() => go()} />
      {items.map((i) => <li key={i}>{i}</li>)}
      <input disabled />
    </main>
  );
}`;
const j = make(JSX, 'src/App.jsx');
const jfind = (st, tag) => D.elements(cm, st).find((e) => e.tag === tag);
out.jsxTags = D.elements(cm, j).map((e) => (e.component ? `${e.tag}*` : e.tag));
out.jsxRead = { cls: D.attr(jfind(j, 'main'), 'class'), style: D.styleOf(jfind(j, 'main')), h1: D.textOf(j, jfind(j, 'h1')) };
let jt = apply(j, D.setAttr(jfind(j, 'main'), 'class', 'wrap wide'));
jt = apply(jt, D.setStyle(jfind(jt, 'main'), 'font-size', '18px'));
jt = apply(jt, D.setStyle(jfind(jt, 'main'), 'padding', ''));
out.jsxMain = jt.doc.line(5).text;
jt = apply(jt, D.setText(jt, jfind(jt, 'h1'), 'Hi {you}'));
out.jsxText = jt.doc.line(6).text;
jt = apply(jt, D.setAttr(jfind(jt, 'h1'), 'className', '{styles.title}'));
out.jsxExpr = jt.doc.line(6).text;
out.jsxCodeStyle = D.styleOf(D.elements(cm, make('const a = <div style={box}>x</div>;', 'a.jsx'))[0]);
const jh = D.canvasHtml(cm, j, 'src/App.jsx');
out.jsxCanvas = {
  main: /<main data-pd="\d+" class="wrap" style="padding: 16px; background-color: red">/.test(jh),
  card: /<div data-pd="\d+" data-pd-component="Card"><\/div>/.test(jh),
  li: /<li data-pd="\d+"><span data-pd-expr>\{i\}<\/span><\/li>/.test(jh),
  input: /<input data-pd="\d+" disabled>/.test(jh),
  css: jh.includes('<link rel="stylesheet" href="./App.css">'),
  handler: jh.includes('onClick') || jh.includes('go()'),
};
out.jsxSnippets = ['card', 'checkbox'].map((id) => D.snippetFor(D.paletteItem(id).html, 'jsx'));
out.jsxComments = [D.toJsx('<p><!<!---->--x--></p>'), D.toJsx('<p>a <!-- b</p>')];
const jput = D.insert(j, jfind(j, 'main'), 'inside', D.snippetFor(D.paletteItem('p').html, 'jsx'));
out.jsxDrop = apply(j, jput.changes).doc.toString().split('\n').slice(8, 11);

// The project's components, and the import a drop of one adds.
out.reactComps = D.components(['src/App.jsx', 'src/components/Card.jsx', 'src/components/Card.test.jsx',
  'node_modules/x/Y.jsx', 'src/utils.jsx', 'src/ui/Button.tsx', '.storybook/Z.jsx'], 'src/App.jsx', 'jsx');
const withBtn = D.withImport(cm, j, 'jsx', 'src/App.jsx', out.reactComps[0], D.insert(j, jfind(j, 'main'), 'inside', '<Button />'));
const jb = apply(j, withBtn.changes);
out.reactImport = jb.doc.toString().split('\n').slice(0, 3);
out.reactAnchor = jb.doc.sliceString(withBtn.anchor, withBtn.anchor + 10);
out.reactAgain = D.withImport(cm, jb, 'jsx', 'src/App.jsx', out.reactComps[0], { changes: { from: 0, insert: '' }, anchor: 0 }).changes;

const VUE = '<template>\n  <div class="a">\n    <MyCard title="a" />\n    <p>x</p>\n  </div>\n</template>\n\n<script setup>\nimport X from \'./X.vue\'\n</script>\n';
const v = make(VUE, 'src/pages/Home.vue');
out.vueSelfClosing = D.elements(cm, v).map((e) => `${e.tag}${e.selfClosing ? '/' : ''}`);
out.vueCanvasCard = /<MyCard data-pd="\d+" data-pd-component="MyCard" title="a" ><\/MyCard>\s*<p data-pd/.test(D.canvasHtml(cm, v, 'src/pages/Home.vue'));
out.vueComps = D.components(['src/components/my-card.vue', 'src/pages/Home.vue', 'src/components/big-thing.vue'], 'src/pages/Home.vue', 'vue');
const vput = D.withImport(cm, v, 'vue', 'src/pages/Home.vue', out.vueComps[0],
  D.insert(v, D.elements(cm, v).find((e) => e.tag === 'div'), 'inside', '<BigThing />'));
const v2 = apply(v, vput.changes);
out.vueImport = v2.doc.toString().split('\n').slice(4, 12);
out.vueAnchor = v2.doc.sliceString(vput.anchor, vput.anchor + 9);
const svp = make('<div>\n  <p>hi</p>\n</div>\n', 'A.svelte');
const sput = D.withImport(cm, svp, 'svelte', 'src/A.svelte', { name: 'Card', path: 'src/lib/Card.svelte' },
  D.insert(svp, D.elements(cm, svp)[0], 'inside', '<Card />'));
out.svelteImport = apply(svp, sput.changes).doc.toString().split('\n').slice(0, 8);
out.htmlComps = D.components(['a/Card.vue'], 'index.html', 'html');
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("designer")
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", d / "cm.js")
    for name in ("codeEditor.js", "codeFeel.js", "codeDesignModel.js"):
        shutil.copy(JS / name, d / name)
    (d / "run.mjs").write_text(SCRIPT.replace("__PAGE__", json.dumps(PAGE)), encoding="utf-8")
    done = subprocess.run(["node", str(d / "run.mjs")], capture_output=True, text=True, timeout=120, cwd=d)
    assert done.returncode == 0, done.stderr[-3000:]
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_page_is_read_off_the_editors_own_tree(result):
    assert result["tags"] == ["html", "head", "title", "body", "main", "h1", "p", "b", "img"]
    assert result["h1"] == {"attr": "top", "text": "Hello", "at": "h1", "from": "h1"}
    assert result["pText"] is None, "an element holding another is not edited as plain text"


def test_a_property_change_is_a_change_to_the_tag(result):
    assert result["addClass"] == '    <h1 id="top" class="title">Hello</h1>'
    assert result["changeId"] == '    <h1 id="head &quot;one&quot;" class="title">Hello</h1>'
    assert result["dropClass"] == '    <h1 id="head &quot;one&quot;">Hello</h1>'
    assert result["style"] == '    <h1 id="head &quot;one&quot;" style="font-size: 32px">Hello</h1>'
    assert result["unsafeAttr"] is None, "an on… handler is never written from the panel"
    assert result["text"] == '    <h1 id="head &quot;one&quot;" style="font-size: 32px">Hi &lt;you&gt; &amp; me</h1>'


def test_a_drop_lands_on_its_own_line_at_the_right_depth(result):
    assert result["inside"] == [
        '  <main class="wrap">',
        '    <h1 id="top">Hello</h1>',
        '    <p>Some <b>bold</b> words.</p>',
        '    <img src="a.png" alt="A">',
        '    <article style="padding: 16px; border: 1px solid #d0d7de; border-radius: 8px">',
        '      <h3>Card title</h3>',
        '      <p>A short description.</p>',
        '    </article>',
        '  </main>',
        '</body>',
    ]
    assert result["insideAnchor"] == "<article"
    assert result["before"] == ['  <main class="wrap">', '    <p>Lead</p>', '    <h1 id="top">Hello</h1>']
    assert result["voidInside"] == ['    <img src="a.png" alt="A">', '    <p>After</p>', '  </main>']


def test_remove_and_move_keep_the_lines_tidy(result):
    assert result["removed"] == ['  <main class="wrap">', '    <h1 id="top">Hello</h1>',
                                 '    <img src="a.png" alt="A">', '  </main>']
    assert result["moved"] == ['  <main class="wrap">', '    <img src="a.png" alt="A">',
                               '    <h1 id="top">Hello</h1>', '    <p>Some <b>bold</b> words.</p>', '  </main>']
    assert result["intoItself"] is None


def test_the_canvas_names_each_element_by_where_it_starts(result):
    assert result["marks"] == 9
    assert result["marksAreStarts"] is True
    assert result["h1Marked"] is True


def test_vue_and_svelte_draw_their_markup_without_their_scripts(result):
    assert result["vue"] == {"hasDiv": True, "script": False, "style": True}
    assert result["svelte"] == {"button": True, "script": False}


def test_the_projects_own_tokens_are_offered(result):
    t = result["tokens"]
    assert {"name": "--brand", "value": "var(--brand)", "shows": "#3b82f6"} in t["colors"]
    assert {"name": "ink", "value": "#111827", "shows": "#111827"} in t["colors"]
    assert {"name": "--gap", "value": "var(--gap)", "shows": "12px"} in t["sizes"]
    assert result["designable"] == [True, True, True, False, True, True, False]
    assert result["twSizes"] == [{"name": "18", "value": "4.5rem", "shows": "4.5rem"}]


def test_jsx_is_read_and_written_as_jsx(result):
    assert result["jsxTags"] == ["main", "h1", "Card*", "li", "input"]
    assert result["jsxRead"] == {"cls": "wrap", "style": {"padding": "16", "background-color": "red"}, "h1": "Hello"}
    assert result["jsxMain"] == "    <main className=\"wrap wide\" style={{ backgroundColor: 'red', fontSize: '18px' }}>"
    assert result["jsxText"] == "      <h1 id=\"top\">Hi &#123;you&#125;</h1>"
    assert result["jsxExpr"] == "      <h1 id=\"top\" className={styles.title}>Hi &#123;you&#125;</h1>"
    assert result["jsxCodeStyle"] is None, "a style worked out in code is left to the code"
    assert result["jsxSnippets"] == [
        "<article style={{ padding: '16px', border: '1px solid #d0d7de', borderRadius: '8px' }}>\n"
        "  <h3>Card title</h3>\n  <p>A short description.</p>\n</article>",
        '<label><input type="checkbox" name="agree" /> I agree</label>',
    ]
    assert result["jsxComments"] == ["<p></p>", "<p>a &lt;!-- b</p>"], "no comment survives, even one a cut puts together"
    assert result["jsxDrop"] == ["      <input disabled />", "      <p>A paragraph of text.</p>", "    </main>"]


def test_jsx_draws_the_markup_it_returns_without_running_it(result):
    assert result["jsxCanvas"] == {"main": True, "card": True, "li": True, "input": True, "css": True, "handler": False}


def test_the_projects_components_join_the_palette_with_their_import(result):
    assert result["reactComps"] == [{"name": "Button", "path": "src/ui/Button.tsx"},
                                    {"name": "Card", "path": "src/components/Card.jsx"}]
    assert result["reactImport"] == ["import React from 'react';", "import './App.css';",
                                     "import Button from './ui/Button';"]
    assert result["reactAnchor"] == "<Button />"
    assert result["reactAgain"] == {"from": 0, "insert": ""}, "an import already there is not added twice"
    assert result["vueSelfClosing"] == ["template", "div", "mycard/", "p", "script"]
    assert result["vueCanvasCard"] is True, "a component's <Card /> is closed for the canvas, not left swallowing what follows"
    assert result["vueComps"] == [{"name": "BigThing", "path": "src/components/big-thing.vue"},
                                  {"name": "MyCard", "path": "src/components/my-card.vue"}]
    assert result["vueImport"] == ["    <BigThing />", "  </div>", "</template>", "", "<script setup>",
                                   "import BigThing from '../components/big-thing.vue';", "import X from './X.vue'", "</script>"]
    assert result["vueAnchor"] == "<BigThing"
    assert result["svelteImport"] == ["<script>", "  import Card from './lib/Card.svelte';", "</script>", "",
                                      "<div>", "  <p>hi</p>", "  <Card />", "</div>"]
    assert result["htmlComps"] == [], "a plain page cannot use a component"
