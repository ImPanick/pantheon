# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2487` — the outline of a written document (`static/js/mdOutline.js`)
and footnotes in its Preview and exports (`mdToHtml(..., {footnotes: true})`
in `static/js/markdown.js`), both wired in `static/js/document.js`.

What is pinned, and why each is a defect if it breaks:

  * the outline lists every heading in order with its level, and a `#` line
    inside a code fence is code, not a heading;
  * a section runs to the next heading at its level or above, so it carries
    its subsections when it moves;
  * moving a section swaps it with the neighbour at the same level inside the
    same parent, keeps the blank line between them, puts the caret on the
    moved heading, and refuses to cross into another parent section;
  * a footnote reference with a note becomes a numbered link, numbered in the
    order the references are read, and a reference with no note stays as typed;
  * a note can run over indented lines, and the notes render as markdown;
  * a reference inside code is code, code inside a note comes back as code,
    and chat (no option) is unchanged;
  * the ribbon offers the outline, the editor draws it, and the Preview and
    both exports ask for footnotes.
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
    (d / "run.mjs").write_text(OUTLINE_SCRIPT, encoding="utf-8")
    proc = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


FOOTNOTE_SCRIPT = harness_import("loadMarkdown") + r"""
const md = await loadMarkdown();
const out = {};
const doc = 'A claim[^b] and[^a] again[^b], a stray [^x] and `[^b]`.\n\n[^a]: First **note**.\n[^b]: Second\n    more of it';
out.on = md.mdToHtml(doc, { shortcodes: false, footnotes: true });
out.off = md.mdToHtml(doc, { shortcodes: false });
out.none = md.mdToHtml('Plain text.', { footnotes: true });
out.codeInNote = md.mdToHtml('Run it[^r].\n\n[^r]: Use `npm ci` first.', { shortcodes: false, footnotes: true });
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
    html = footnotes["on"]
    first = html.index('data-footnote="1"')
    assert html.index('data-footnote="2"') > first
    # `[^b]` is read first, so it is note 1, and its second use is 1 again.
    assert html.count('data-footnote="1"') == 2
    assert html.count('data-footnote="2"') == 1
    assert '<li data-footnote-note="1"><p>Second</p>\n<p>more of it</p></li>' in html
    assert '<li data-footnote-note="2"><p>First <strong>note</strong>.</p></li>' in html
    assert '<section class="footnotes" aria-label="Footnotes">' in html


@node
def test_a_reference_without_a_note_or_in_code_stays_as_typed(footnotes):
    html = footnotes["on"]
    assert "[^x]" in html
    assert "<code>[^b]</code>" in html
    assert "[^a]:" not in html


@node
def test_code_in_a_note_comes_back_as_code(footnotes):
    assert '<li data-footnote-note="1"><p>Use <code>npm ci</code> first.</p></li>' in footnotes["codeInNote"]
    assert "___" not in footnotes["codeInNote"]


@node
def test_chat_markdown_is_unchanged(footnotes):
    assert "footnote" not in footnotes["off"]
    assert "[^a]: First" in footnotes["off"]
    assert "footnotes" not in footnotes["none"]


def test_the_ribbon_offers_the_outline_and_the_editor_draws_it():
    assert "{ dd: 'outline'," in RIBBON_JS and "outline: svg(" in RIBBON_JS
    assert "import mdOutline from './mdOutline.js';" in DOC_JS
    assert "if (kind === 'outline') _fillOutlineMenu(menu);" in DOC_JS
    assert "outline: []," in DOC_JS
    assert "mdOutline.moveSection(text, outline, i, dir)" in DOC_JS
    assert "_replaceRange(ta, move.from, move.to, move.insert);" in DOC_JS
    assert ".md-outline-menu {" in CSS and ".md-outline-row {" in CSS


def test_the_preview_and_both_exports_ask_for_footnotes():
    assert DOC_JS.count("footnotes: true }") == 3
    assert "addEventListener('click', _followFootnote, true)" in DOC_JS
    assert "sup.footnote-ref a" in CSS and ".footnotes {" in CSS
