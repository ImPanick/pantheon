# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2481` — the writing ribbon over a markdown document
(`static/js/mdRibbon.js`, wired in `static/js/document.js`).

The ribbon's edits are worked out from plain text, so they are driven under
node against the module itself. What is pinned, and why each is a defect if
it breaks:

  * a paragraph style replaces the marker that is there (`## ` over `# `,
    never `## # `), Normal text takes it off, blank lines stay blank, and
    the cursor stays on the same word;
  * a nested numbered item indents under its parent's words (three spaces
    for `1. `), and outdent takes back exactly that;
  * clearing formatting takes off emphasis, code and link markup, and
    leaves `snake_case_words` and pictures alone;
  * the buttons light from the markup at the cursor, and nothing inside a
    code span counts as bold or italic;
  * a table, a formula and a footnote each land as their own paragraph, as
    one edit (one undo), with the cursor where the writer types next;
  * every control on the ribbon reaches code that handles it, and the
    toolbar's own copies of those controls step aside while it shows.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_function

ROOT = Path(__file__).resolve().parents[1]
DOC_JS = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import R from './mdRibbon.js';
const out = {};
const doc = '# Title\n\nSome **bold** and *it* text\n\n- a\n1. one\n```\n**not bold**\n```\nend';
const at = (s) => doc.indexOf(s);

out.styleSwap = R.setBlockStyle(doc, at('Title') + 2, at('Title') + 2, 'h2');
out.styleNormal = R.setBlockStyle(doc, 0, 0, 'p');
out.styleSame = R.setBlockStyle(doc, 0, 0, 'h1');
out.styleQuote = R.setBlockStyle('a\n\nb', 0, 4, 'quote');
out.kinds = ['Title', 'Some', '- a', '1. one', 'not bold', 'end'].map((s) => R.blockStyleAt(doc, at(s) + 1));

out.indentOl = R.shiftIndent('1. one\n2. two', 9, 9, 1);
out.outdentOl = R.shiftIndent('1. one\n   2. two', 12, 12, -1);
out.indentUl = R.shiftIndent('- a\n- b', 5, 5, 1);

out.clear = R.clearInline('**a** *b* ~~c~~ `d` [e](f) __g__ _h_ snake_case_words ![pic](p.png)');

out.marks = {
  bold: [...R.inlineMarksAt(doc, at('bold') + 1)],
  italic: [...R.inlineMarksAt(doc, at('it*') + 1)],
  plain: [...R.inlineMarksAt(doc, at('text') + 1)],
  code: [...R.inlineMarksAt('say `**x**` now', 7)],
};

const apply = (t, e) => t.slice(0, e.from) + e.insert + t.slice(e.to);
const tbl = R.insertTable('Intro', 5, 2, 3);
out.table = { text: apply('Intro', tbl), sel: apply('Intro', tbl).slice(tbl.selFrom, tbl.selTo) };
const math = R.insertMath('Before after', 6);
out.math = { text: apply('Before after', math), caret: math.selFrom };
const fn1 = R.insertFootnote('Claim one.', 5);
const t1 = apply('Claim one.', fn1);
const fn2 = R.insertFootnote(t1, t1.indexOf('one.') + 4);
out.footnote = { first: t1, second: apply(t1, fn2), caretAtEnd: fn2.selFrom === apply(t1, fn2).length, oneEdit: fn1.to === 'Claim one.'.length };
out.count = R.countWords("It's a well-known fact: 3.5 x faster.");

out.items = R.RIBBON_GROUPS.flatMap((g) => g.items.map((i) => ({ md: i.md || null, dd: i.dd || null, act: i.act || null, label: i.label })));
out.styles = R.STYLES.map((s) => s[0]);
out.html = R.ribbonHtml('');
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("ribbon")
    shutil.copy(ROOT / "static/js/mdRibbon.js", d / "mdRibbon.js")
    (d / "util").mkdir()
    shutil.copy(ROOT / "static/js/util/escapeHtml.js", d / "util" / "escapeHtml.js")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    proc = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@node
def test_a_paragraph_style_replaces_the_marker_and_keeps_the_cursor(result):
    swap = result["styleSwap"]
    assert swap["insert"] == "## Title"
    assert swap["selFrom"] == len("## Ti")  # still between "Ti" and "tle"
    assert result["styleNormal"]["insert"] == "Title"
    assert result["styleSame"] is None
    assert result["styleQuote"]["insert"] == "> a\n\n> b"
    assert result["kinds"] == ["h1", "p", "ul", "ol", "code", "p"]


@node
def test_indent_follows_the_list_marker(result):
    assert result["indentOl"]["insert"] == "   2. two"
    assert result["outdentOl"]["insert"] == "2. two"
    assert result["indentUl"]["insert"] == "  - b"


@node
def test_clearing_formatting_leaves_words_and_pictures_alone(result):
    assert result["clear"] == "a b c d e g h snake_case_words ![pic](p.png)"


@node
def test_buttons_light_from_the_markup_and_code_is_not_emphasis(result):
    m = result["marks"]
    assert m["bold"] == ["bold"]
    assert m["italic"] == ["italic"]
    assert m["plain"] == []
    assert m["code"] == ["code"]


@node
def test_inserted_blocks_are_paragraphs_and_one_edit(result):
    t = result["table"]
    assert t["text"] == (
        "Intro\n\n| Column 1 | Column 2 | Column 3 |\n| --- | --- | --- |\n"
        "|   |   |   |\n|   |   |   |\n"
    )
    assert t["sel"] == "Column 1"
    m = result["math"]
    assert m["text"] == "Before\n\n$$\n\n$$\n\n after"
    assert m["text"][m["caret"] - 3:m["caret"] + 1] == "$$\n\n"
    f = result["footnote"]
    assert f["first"] == "Claim[^1] one.\n\n[^1]: "
    assert f["second"] == "Claim[^1] one.[^2]\n\n[^1]: \n\n[^2]: "
    assert f["caretAtEnd"] and f["oneEdit"]
    assert result["count"] == {"words": 7, "chars": 37, "minutes": 1}


def _function_body(name):
    return js_function(DOC_JS, f"function {name}(")


@node
def test_every_ribbon_control_reaches_a_handler(result):
    handlers = _function_body("applyMdFormat") + _function_body("_ribbonEdit")
    for item in result["items"]:
        assert item["label"], item
        if item["md"]:
            assert f"'{item['md']}'" in handlers or f"{item['md']}:" in handlers, item
    dropdowns = _function_body("_showMdDropdown")
    for dd in [i["dd"] for i in result["items"] if i["dd"]]:
        assert re.search(rf"\b{dd}:", dropdowns), dd
    ribbon_init = _function_body("initMdRibbon")
    for act in [i["act"] for i in result["items"] if i["act"]]:
        assert f"'{act}'" in ribbon_init, act
    assert all(s.startswith("style:") for s in result["styles"])
    assert "_ribbonEdit(action" in _function_body("applyMdFormat")
    # Every button in the markup has a name a screen reader can say.
    buttons = re.findall(r"<button[^>]*>", result["html"])
    assert len(buttons) == len(result["items"])
    assert all('aria-label="' in b for b in buttons)


def test_the_toolbar_steps_aside_for_the_ribbon():
    moved = re.findall(r"<button[^>]*md-ribbon-moves[^>]*>", DOC_JS)
    faces = sorted(
        (re.search(r'data-(?:md|dd)="([a-z]+)"', b) or re.search(r'id="(md-toolbar-attach-btn)"', b)).group(1)
        for b in moved
    )
    assert faces == ["bold", "code", "heading", "italic", "link", "list", "md-toolbar-attach-btn", "strike"]
    assert ".doc-md-toolbar.has-ribbon .md-ribbon-moves { display: none !important; }" in CSS
    # Shown on a markdown document while it is written, never in Preview or on a PDF.
    assert "_syncMdRibbon(lang === 'markdown' && !_mdActive && !isForm)" in DOC_JS
    assert 'id="doc-md-ribbon"' in DOC_JS and "initMdRibbon();" in DOC_JS


def test_the_ribbon_uses_the_shared_escaper_not_its_own():
    """The ribbon writes its labels and actions into attributes, so it takes
    the shared five-character escaper (`static/js/util/escapeHtml.js`, `B866`)
    and keeps no local copy that could drift to fewer characters."""
    src = (ROOT / "static/js/mdRibbon.js").read_text(encoding="utf-8")
    assert re.search(r"^import \{ esc \} from '\./util/escapeHtml\.js';", src, re.M)
    assert not re.search(r"^\s*(const|let|var)\s+esc\s*=|function\s+esc\s*\(", src, re.M)
