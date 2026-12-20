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
out.designable = ['a.html', 'b.vue', 'c.svelte', 'd.py'].map(D.designable);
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
    assert result["designable"] == [True, True, True, False]
