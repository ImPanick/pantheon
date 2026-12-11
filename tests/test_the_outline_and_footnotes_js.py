# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2487` — the outline of a written document (`static/js/mdOutline.js`)
and footnotes in its Preview and exports, both wired in `static/js/document.js`.
Footnotes are drawn by chat markdown's one renderer
(`static/js/markdown/extras.js:extractFootnotes`, PR 206), for chat and
documents alike; the document adds only the jump from a number to its note.

What is pinned, and why each is a defect if it breaks:

  * the outline lists every heading in order with its level, and a `#` line
    inside a code fence is code, not a heading;
  * a section runs to the next heading at its level or above, so it carries
    its subsections when it moves;
  * moving a section swaps it with the neighbour at the same level inside the
    same parent, keeps the blank line between them, puts the caret on the
    moved heading, and refuses to cross into another parent section;
  * what the document's Preview renders for footnotes is what chat renders:
    numbered in the order the references are read, a reference with no note
    stays as typed, a reference inside code is code, and code inside a note
    comes back as code;
  * the ribbon offers the outline and the editor draws it; a number in the
    Preview is a keyboard stop that goes to the note at its place in the list,
    and no second footnote renderer comes back.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.markdown_harness import harness_import

ROOT = Path(__file__).resolve().parents[1]
DOC_JS = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
RIBBON_JS = (ROOT / "static/js/mdRibbon.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

OUTLINE_SCRIPT = r"""
import O from './mdOutline.js';
const out = {};
const doc = '# Book\n\n## One\n\nFirst.\n\n### One A\n\nSub.\n\n## Two\n\nSecond.\n\n```\n## not a heading\n```\n\n## Three\n\nThird.\n';
const ol = O.outlineOf(doc);
out.heads = ol.map((h) => [h.level, h.text]);
out.oneSection = doc.slice(ol[1].from, ol[1].to);
out.current = O.currentHeading(ol, doc.indexOf('Sub.'));
out.before = O.currentHeading(O.outlineOf('Intro\n\n# A'), 0);
const apply = (t, e) => t.slice(0, e.from) + e.insert + t.slice(e.to);
const down = O.moveSection(doc, ol, 1, 1);
out.down = apply(doc, down);
out.downCaret = apply(doc, down).slice(down.selFrom, down.selFrom + 6);
const up = O.moveSection(doc, ol, 4, -1);
out.up = apply(doc, up);
out.upCaret = apply(doc, up).slice(up.selFrom, up.selFrom + 8);
out.firstUp = O.moveSection(doc, ol, 1, -1);
out.lastDown = O.moveSection(doc, ol, 4, 1);
out.subAcross = O.moveSection(doc, ol, 2, 1);
out.top = O.moveSection(doc, ol, 0, 1);
const cousins = '## One\n\n### A\n\n## Two\n\n### B\n';
out.cousin = O.moveSection(cousins, O.outlineOf(cousins), 1, 1);
const noEnd = '## A\n\na\n\n## B\n\nb';
out.noEnd = apply(noEnd, O.moveSection(noEnd, O.outlineOf(noEnd), 0, 1));
out.cleaned = O.outlineOf('## **Bold** `code`\n#\n').map((h) => h.text);
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def outline(tmp_path_factory):
    d = tmp_path_factory.mktemp("outline")
    for name in ("mdOutline.js", "mdRibbon.js"):
        shutil.copy(ROOT / "static/js" / name, d / name)
    (d / "util").mkdir()
    shutil.copy(ROOT / "static/js/util/escapeHtml.js", d / "util" / "escapeHtml.js")
    (d / "run.mjs").write_text(OUTLINE_SCRIPT, encoding="utf-8")
    proc = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


FOOTNOTE_SCRIPT = harness_import("loadMarkdown") + r"""
const md = await loadMarkdown();
const out = {};
const doc = 'A claim[^b] and[^a] again[^b], a stray [^x] and `[^b]`.\n\n[^a]: First **note**.\n[^b]: Second.';
out.doc = md.mdToHtml(doc, { shortcodes: false });
out.chat = md.mdToHtml(doc);
out.codeInNote = md.mdToHtml('Run it[^r].\n\n[^r]: Use `npm ci` first.', { shortcodes: false });
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def footnotes():
    proc = subprocess.run(["node", "--input-type=module", "-e", FOOTNOTE_SCRIPT],
                          cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@node
def test_the_outline_lists_headings_and_skips_code(outline):
    assert outline["heads"] == [[1, "Book"], [2, "One"], [3, "One A"], [2, "Two"], [2, "Three"]]
    assert outline["cleaned"] == ["Bold code"]


@node
def test_a_section_carries_its_subsections(outline):
    assert outline["oneSection"] == "## One\n\nFirst.\n\n### One A\n\nSub.\n\n"
    assert outline["current"] == 2
    assert outline["before"] == -1


@node
def test_moving_a_section_swaps_it_with_its_neighbour(outline):
    assert outline["down"] == (
        "# Book\n\n## Two\n\nSecond.\n\n```\n## not a heading\n```\n\n"
        "## One\n\nFirst.\n\n### One A\n\nSub.\n\n## Three\n\nThird.\n"
    )
    assert outline["downCaret"] == "## One"
    assert outline["up"].index("## Three") < outline["up"].index("## Two")
    assert outline["upCaret"] == "## Three"
    assert outline["noEnd"] == "## B\n\nb\n\n## A\n\na"


@node
def test_a_section_never_moves_out_of_its_parent(outline):
    assert outline["firstUp"] is None
    assert outline["lastDown"] is None
    assert outline["subAcross"] is None
    assert outline["top"] is None
    # `### A` under One never passes `### B` under Two.
    assert outline["cousin"] is None


@node
def test_footnotes_are_numbered_in_reading_order(footnotes):
    html = footnotes["doc"]
    # `[^b]` is read first, so it is note 1, and its second use is 1 again.
    assert html.count('<sup class="md-fnref" title="Second.">1</sup>') == 2
    assert html.count('<sup class="md-fnref" title="First note.">2</sup>') == 1
    assert '<section class="md-footnotes"><ol><li>Second.</li><li>First <strong>note</strong>.</li></ol></section>' in html


@node
def test_a_reference_without_a_note_or_in_code_stays_as_typed(footnotes):
    html = footnotes["doc"]
    assert "[^x]" in html
    assert "<code>[^b]</code>" in html
    assert "[^a]:" not in html


@node
def test_code_in_a_note_comes_back_as_code(footnotes):
    assert "<li>Use <code>npm ci</code> first.</li>" in footnotes["codeInNote"]
    assert "___" not in footnotes["codeInNote"]


@node
def test_a_document_and_chat_draw_footnotes_the_same_way(footnotes):
    assert footnotes["doc"] == footnotes["chat"]


def test_the_ribbon_offers_the_outline_and_the_editor_draws_it():
    assert "{ dd: 'outline'," in RIBBON_JS and "outline: svg(" in RIBBON_JS
    assert "import mdOutline from './mdOutline.js';" in DOC_JS
    assert "if (kind === 'outline') _fillOutlineMenu(menu);" in DOC_JS
    assert "outline: []," in DOC_JS
    assert "mdOutline.moveSection(text, outline, i, dir)" in DOC_JS
    assert "_replaceRange(ta, move.from, move.to, move.insert);" in DOC_JS
    assert ".md-outline-menu {" in CSS and ".md-outline-row {" in CSS


def test_a_footnote_number_in_the_preview_goes_to_its_note():
    follow = DOC_JS[DOC_JS.index("function _followFootnote(e) {"):]
    follow = follow[:follow.index("\n  }\n")]
    assert "closest?.('sup.md-fnref')" in follow
    assert "`.md-footnotes > ol > li:nth-child(${n})`" in follow
    assert "addEventListener('click', _followFootnote, true)" in DOC_JS
    assert "if (e.key === 'Enter') _followFootnote(e);" in DOC_JS
    assert "preview.querySelectorAll('sup.md-fnref').forEach((ref) => {" in DOC_JS
    assert ".doc-md-preview .md-footnotes li.is-flash {" in CSS


def test_there_is_one_footnote_renderer():
    """The document had its own pass behind a `footnotes` option until chat
    markdown drew footnotes too (PR 206); two renderers meant two answers to
    what `[^1]` means. One stays."""
    md = (ROOT / "static/js/markdown.js").read_text(encoding="utf-8")
    assert md.count("extractFootnotes(") == 1
    assert "opts.footnotes" not in md and "footnote-ref" not in md
    assert "footnotes: true" not in DOC_JS
    assert "sup.footnote-ref" not in CSS and "\n.footnotes {" not in CSS
