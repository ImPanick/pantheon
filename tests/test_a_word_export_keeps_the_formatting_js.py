# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2486` — *Export as Word* keeps what the writer wrote (`static/js/mdDocx.js`).

Before, the export knew three heading levels, bold and italic, and wrote every
line as its own paragraph: a list came out as lines starting with `- `, a
table as pipes, a link as brackets, a code block as fences.

What is pinned, and why each is a defect if it breaks. Each runs the real
converter against the real vendored `static/lib/docx.umd.min.js` and reads
the `.docx` it makes:

  * all six heading levels are Word's heading styles, so the Navigation pane
    and a table of contents see them;
  * lines that follow each other are one paragraph with line breaks, as the
    preview shows them, and a blank line starts a new paragraph;
  * bulleted and numbered lists are Word lists, nested by indent, and a
    numbered list starting at 3 starts at 3; checklists show their boxes;
  * a table is a Word table, its header row bold and repeated on each page,
    each column aligned as its `:--:` says;
  * links are links (only web and mail addresses: a `javascript:` link is its
    text), code is in a code font, strikethrough is struck, footnotes are
    Word footnotes numbered in reading order, a formula keeps its source;
  * a picture comes through when its bytes can be had, and its words when not;
  * a document in a programming language is code, not headings and lists;
  * the paper is Letter where Letter is the custom and A4 elsewhere.
"""
from __future__ import annotations

import base64
import io
import json
import re
import shutil
import subprocess
import zipfile
from pathlib import Path
from xml.dom import minidom

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOCX_BUNDLE = ROOT / "static" / "lib" / "docx.umd.min.js"
MODULE = ROOT / "static" / "js" / "mdDocx.js"
DOC_JS = (ROOT / "static" / "js" / "document.js").read_text(encoding="utf-8")

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

# A 2x1 red PNG.
PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAIAAAABCAIAAAB7QOjdAAAAEElEQVR4nGP4z8DAwMDAAAAHAAH/8V+fPwAAAABJRU5ErkJggg==")

SAMPLE = """# One
## Two
### Three
#### Four
##### Five
###### Six

First line
second line

New paragraph with **bold**, *italic*, ~~gone~~, `x = 1`, [a link](https://example.com) and [bad](javascript:alert(1)).

- apple
  - green apple
- pear

3. third
4. fourth

- [x] done thing
- [ ] open thing

> A quoted line

```python
def f():
    return 1
```

| Left | Middle | Right |
|:-----|:------:|------:|
| a | b | 1 |

---

$$
E = mc^2
$$

A claim[^src] and another[^two]. ![a chart](/static/chart.png) ![gone](https://elsewhere.example/x.png)

[^two]: Second note.
[^src]: First note.
"""


def build(tmp_path: Path, md: str, *, locale: str = "en-GB", code: str = "", image: bool = True) -> dict:
    tmp_path.mkdir(parents=True, exist_ok=True)
    case = tmp_path / "case.cjs"
    out = tmp_path / "out.docx"
    case.write_text(
        "globalThis.self = globalThis; globalThis.window = globalThis;\n"
        f"const docx = require({json.dumps(str(DOCX_BUNDLE))});\n"
        "const fs = require('fs');\n"
        f"const png = Buffer.from({json.dumps(base64.b64encode(PNG).decode())}, 'base64');\n"
        "const seen = [];\n"
        f"const loadImage = {'true' if image else 'false'} ? async (src) => {{ seen.push(src); "
        "return src.startsWith('/') ? { data: new Uint8Array(png), type: 'png', width: 1200, height: 600 } : null; } : null;\n"
        f"import({json.dumps(MODULE.as_uri())}).then(async (m) => {{\n"
        "  const [md, locale, code] = JSON.parse(process.argv[2]);\n"
        "  const doc = await m.default.buildDocument(docx, md, { title: 'Sample', locale, code, loadImage });\n"
        "  fs.writeFileSync(process.argv[3], await docx.Packer.toBuffer(doc));\n"
        "  console.log(JSON.stringify({ seen }));\n"
        "}).catch((e) => { console.error(e); process.exit(1); });\n",
        encoding="utf-8")
    proc = subprocess.run(["node", str(case), json.dumps([md, locale, code]), str(out)],
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    with zipfile.ZipFile(io.BytesIO(out.read_bytes())) as z:
        parts = {n: z.read(n) for n in z.namelist()}
    for name, data in parts.items():
        if name.endswith(".xml") or name.endswith(".rels"):
            minidom.parseString(data)   # every part parses
    text = {n: d.decode("utf-8") for n, d in parts.items() if n.endswith((".xml", ".rels"))}
    text["_seen"] = json.loads(proc.stdout.strip().splitlines()[-1])["seen"]
    text["_media"] = [n for n in parts if n.startswith("word/media/")]
    return text


@pytest.fixture(scope="module")
def sample(tmp_path_factory):
    return build(tmp_path_factory.mktemp("docx"), SAMPLE)


def _paras(xml: str) -> list[str]:
    return re.findall(r"<w:p>.*?</w:p>|<w:p [^>]*>.*?</w:p>", xml, re.S)


def _texts(p: str) -> str:
    return "".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p))


def test_all_six_headings_are_word_headings(sample):
    doc = sample["word/document.xml"]
    for n, word in enumerate(["One", "Two", "Three", "Four", "Five", "Six"], 1):
        p = next(p for p in _paras(doc) if _texts(p) == word)
        assert f'<w:pStyle w:val="Heading{n}"/>' in p


def test_lines_are_breaks_and_a_blank_line_is_a_new_paragraph(sample):
    doc = sample["word/document.xml"]
    p = next(p for p in _paras(doc) if "First line" in p)
    assert "<w:br/>" in p and "second line" in p
    assert "New paragraph" not in p


def test_inline_marks_links_and_code(sample):
    doc = sample["word/document.xml"]
    p = next(p for p in _paras(doc) if "New paragraph" in p)
    assert re.search(r"<w:b/>.*?bold", p)
    assert re.search(r"<w:i/>.*?italic", p)
    assert re.search(r"<w:strike/>.*?gone", p)
    assert re.search(r'Consolas.*?x = 1', p)
    assert "<w:hyperlink" in p and ">a link<" in p
    rels = sample["word/_rels/document.xml.rels"]
    assert 'Target="https://example.com"' in rels
    assert "javascript" not in rels and "javascript" not in doc
    assert ">bad<" in p


def test_lists_are_word_lists_nested_and_numbered_from_their_start(sample):
    doc = sample["word/document.xml"]
    num = sample["word/numbering.xml"]
    apple = next(p for p in _paras(doc) if _texts(p) == "apple")
    green = next(p for p in _paras(doc) if _texts(p) == "green apple")
    third = next(p for p in _paras(doc) if _texts(p) == "third")
    fourth = next(p for p in _paras(doc) if _texts(p) == "fourth")
    assert '<w:ilvl w:val="0"/>' in apple and '<w:ilvl w:val="1"/>' in green
    numid = lambda p: re.search(r'<w:numId w:val="(\d+)"/>', p).group(1)
    assert numid(third) == numid(fourth) != numid(apple)
    assert '<w:start w:val="3"/>' in num
    assert 'w:val="bullet"' in num and 'w:val="decimal"' in num


def test_checklists_show_their_boxes(sample):
    doc = sample["word/document.xml"]
    assert _texts(next(p for p in _paras(doc) if "done thing" in p)).startswith("☒")
    assert _texts(next(p for p in _paras(doc) if "open thing" in p)).startswith("☐")


def test_a_quote_is_indented_with_a_rule_beside_it(sample):
    p = next(p for p in _paras(sample["word/document.xml"]) if "A quoted line" in p)
    assert "<w:ind" in p and "<w:pBdr>" in p and "<w:i/>" in p


def test_a_code_block_is_one_shaded_block_in_a_code_font(sample):
    p = next(p for p in _paras(sample["word/document.xml"]) if "def f():" in p)
    assert "Consolas" in p and 'w:fill="F2F2F2"' in p and "<w:br/>" in p
    assert "    return 1" in _texts(p)
    assert "```" not in sample["word/document.xml"]


def test_a_table_is_a_word_table_with_its_alignment(sample):
    doc = sample["word/document.xml"]
    table = re.search(r"<w:tbl>.*?</w:tbl>", doc, re.S).group(0)
    rows = re.findall(r"<w:tr>.*?</w:tr>|<w:tr [^>]*>.*?</w:tr>", table, re.S)
    assert len(rows) == 2
    assert "<w:tblHeader/>" in rows[0] and rows[0].count("<w:b/>") >= 3
    cells = re.findall(r"<w:tc>.*?</w:tc>", rows[1], re.S)
    assert [_texts(c) for c in cells] == ["a", "b", "1"]
    assert '<w:jc w:val="center"/>' in cells[1] and '<w:jc w:val="right"/>' in cells[2]
    assert "|" not in _texts(table)


def test_a_rule_and_a_formula(sample):
    doc = sample["word/document.xml"]
    assert any("<w:pBdr><w:bottom" in p for p in _paras(doc))
    p = next(p for p in _paras(doc) if "E = mc^2" in p)
    assert '<w:jc w:val="center"/>' in p and "Cambria Math" in p
    assert "$$" not in doc


def test_footnotes_are_word_footnotes_in_reading_order(sample):
    doc = sample["word/document.xml"]
    refs = re.findall(r'<w:footnoteReference w:id="(\d+)"/>', doc)
    assert refs == ["1", "2"]
    notes = sample["word/footnotes.xml"]
    first = re.search(r'<w:footnote w:id="1">.*?</w:footnote>', notes, re.S).group(0)
    second = re.search(r'<w:footnote w:id="2">.*?</w:footnote>', notes, re.S).group(0)
    assert "First note." in first and "Second note." in second
    assert "[^" not in doc


def test_a_picture_comes_through_or_its_words_do(sample):
    assert sample["_seen"] == ["/static/chart.png", "https://elsewhere.example/x.png"]
    assert len(sample["_media"]) == 1
    doc = sample["word/document.xml"]
    assert "<w:drawing>" in doc and 'descr="a chart"' in doc
    # 1200 px wide is scaled to the text width, keeping its shape.
    ext = re.search(r'<wp:extent cx="(\d+)" cy="(\d+)"/>', doc)
    assert int(ext.group(1)) == 2 * int(ext.group(2))
    assert int(ext.group(1)) == 600 * 9525
    assert "[gone]" in doc


def test_the_title_and_the_paper(tmp_path):
    a4 = build(tmp_path / "a", "hi", locale="en-GB")
    letter = build(tmp_path / "b", "hi", locale="en-US")
    assert '<w:pgSz w:w="11906" w:h="16838"' in a4["word/document.xml"]
    assert '<w:pgSz w:w="12240" w:h="15840"' in letter["word/document.xml"]
    assert "<dc:title>Sample</dc:title>" in a4["docProps/core.xml"]


def test_a_code_document_stays_code(tmp_path):
    out = build(tmp_path, "# a comment\n- not a list\nx = 1", code="python")
    doc = out["word/document.xml"]
    assert "Heading1" not in doc and "<w:numPr>" not in doc
    assert "# a comment" in doc and "- not a list" in doc and "Consolas" in doc


def test_the_editor_uses_the_converter_and_reaches_only_its_own_server():
    fn = DOC_JS[DOC_JS.index("async function exportAsDocx("):DOC_JS.index("async function deleteActiveDocument(")]
    assert "mdDocx.buildDocument(window.docx, text" in fn
    assert "loadImage: _docxImage" in fn
    img = DOC_JS[DOC_JS.index("async function _docxImage("):DOC_JS.index("async function exportAsDocx(")]
    assert "url.protocol !== 'data:' && url.origin !== location.origin" in img
