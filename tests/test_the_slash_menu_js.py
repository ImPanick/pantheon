# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2483` — the slash menu in a written document (`static/js/mdSlash.js`,
wired in `static/js/document.js`), and the assistant writing at the cursor
when asked with nothing selected (`src/document_assist.py`).

What is pinned, and why each is a defect if it breaks:

  * a `/` opens the menu only at the start of a line or after a space, so a
    date (`1/2`), a path (`/usr/bin`) or a slash in a code fence never
    interrupts the writer;
  * a query narrows the menu, label matches first, and a query that matches
    nothing gives no menu;
  * a section command works on the section the cursor is in, its
    subsections included, up to the next heading at its level, never past
    it, and a `#` line inside a code fence is not a heading;
  * every command the menu offers reaches code that runs it: a format the
    toolbar knows, an action the assistant knows, or the assistant's menu;
  * picking takes the typed `/word` out first, and the menu takes the
    arrow keys, Enter and Escape before either editor does;
  * "Ask AI" with nothing selected writes at the cursor as its own paragraph.
"""
import importlib.util
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DOC_JS = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_spec = importlib.util.spec_from_file_location("document_assist", ROOT / "src/document_assist.py")
da = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(da)

FENCE = "`" * 3
DOC = (
    "# Essay\n\nIntro text.\n\n"
    "## Part one\n\nFirst point.\n\n### Detail\n\nMore on it.\n\n"
    f"{FENCE}\n# not a heading\n{FENCE}\n\n"
    "## Part two\n\nSecond point.\n"
)

SCRIPT = r"""
import S from './mdSlash.js';
import R from './mdRibbon.js';
const doc = %s;
const at = (s) => doc.indexOf(s);
const sec = (p) => { const r = S.sectionAt(doc, p); return doc.slice(r.from, r.to); };
const q = (t, p = t.length) => S.slashQuery(t, p);
console.log(JSON.stringify({
  lineStart: q('/'),
  afterSpace: q('some words /tab'),
  date: q('due 1/2'),
  path: q('see /usr/bin'),
  digitFirst: q('/2'),
  inFence: q('```\n/', 5),
  tooLong: q('/' + 'a'.repeat(30)),
  filterTa: S.filterSlash('ta').map((c) => c.id),
  filterNone: S.filterSlash('zzzz').length,
  all: S.filterSlash('').length,
  secDetail: sec(at('More on')),
  secPartOne: sec(at('First point')),
  secFence: sec(at('# not a heading')),
  secIntro: sec(at('Intro')),
  ribbonMd: R.RIBBON_GROUPS.flatMap((g) => g.items.map((i) => i.md).filter(Boolean)).concat(R.STYLES.map((s) => s[0])),
  snippets: Object.keys(S.TEMPLATE_SNIPPETS),
  commands: S.SLASH_COMMANDS.map((c) => ({ id: c.id, md: c.md || '', assist: c.assist || '', open: c.open || '', insert: c.insert || '' })),
}));
""" % json.dumps(DOC)


@pytest.fixture(scope="module")
def got():
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    out = subprocess.run(
        ["node", "--input-type=module", "-e", SCRIPT],
        cwd=ROOT / "static/js", capture_output=True, text=True, timeout=60, check=True,
    ).stdout
    return json.loads(out)


@node
def test_a_slash_opens_the_menu_only_where_a_command_can_start(got):
    assert got["lineStart"] == {"from": 0, "to": 1, "query": ""}
    assert got["afterSpace"]["query"] == "tab" and got["afterSpace"]["from"] == len("some words ")
    for key in ("date", "path", "digitFirst", "inFence", "tooLong"):
        assert got[key] is None, key


@node
def test_a_query_narrows_the_menu(got):
    assert got["filterTa"][0] == "table"
    assert got["filterNone"] == 0
    assert got["all"] == len(got["commands"])


@node
def test_a_section_is_its_heading_to_the_next_at_its_level(got):
    assert got["secDetail"] == "### Detail\n\nMore on it.\n\n" + FENCE + "\n# not a heading\n" + FENCE
    assert got["secPartOne"].startswith("## Part one") and "### Detail" in got["secPartOne"]
    assert "## Part two" not in got["secPartOne"] and not got["secPartOne"].endswith("\n")
    # A `#` line in a fence is text, not the start of a section.
    assert got["secFence"].startswith("### Detail")
    assert got["secIntro"].startswith("# Essay") and got["secIntro"].endswith("Second point.")


@node
def test_every_command_reaches_code_that_runs_it(got):
    # A format is one the ribbon already offers (whose wiring
    # `test_the_writing_ribbon_js.py` pins), or a size of its table.
    for c in got["commands"]:
        if c["md"]:
            assert c["md"] in got["ribbonMd"] or c["md"].startswith("table:"), c
        elif c["assist"]:
            assert c["assist"] in da.ACTIONS, c
        elif c["insert"]:
            # `B2485`: a template field, run by `_insertTemplateField`
            # (pinned in `test_document_templates.py`); `B2560`: the other
            # template pieces, by `_insertTemplateSnippet`.
            assert c["insert"] == "field" or c["insert"] in got["snippets"], c
        else:
            assert c["open"] == "assist", c
    assert "startsWith('table:')" in DOC_JS


def test_picking_takes_the_typed_word_out_and_the_menu_has_the_keys_first():
    start = DOC_JS.index("function _slashPick(")
    fn = DOC_JS[start: DOC_JS.index("\n  function ", start + 20)]
    cut = fn.index("_replaceRange(ta, from, to, '')")
    assert cut < fn.index("applyMdFormat(cmd.md)")
    assert cut < fn.index("mdSlash.sectionAt(ta.value, from)")
    assert "_runAssist(cmd.assist, { span: [sec.from, sec.to] })" in fn
    # Captured on the document, so neither editor sees Enter or the arrows.
    assert "document.addEventListener('keydown', _slashKeys, true)" in DOC_JS
    # It opens on a slash just typed, not one pasted in.
    assert "(!_slash && (q.query !== '' || !grewByOne))" in DOC_JS
    # A section span is sent instead of the selection.
    assert "const start = span ? span[0] : ta.selectionStart;" in DOC_JS


def test_ask_ai_with_nothing_selected_writes_at_the_cursor():
    msgs = da.build_messages("custom", before="Dear team,", instruction="a short thank-you note")
    assert "Nothing is selected" in msgs[1]["content"]
    assert da.clean_reply("Thanks all.", selection="", action="custom") == "Thanks all."
    assert da.splice("Dear team,", 10, 10, "Thanks all.", action="custom") == "Dear team,\n\nThanks all."
    # With a selection it still replaces in place.
    assert da.splice("a b c", 2, 3, "X", action="custom") == "a X c"
