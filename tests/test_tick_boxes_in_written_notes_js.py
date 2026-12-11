# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2493` — a box in a written note ticks from its card, and stays ticked.

The owner, 2026-12-09, picking how far note checklists go: "Tick boxes in
written notes". A written note draws `- [ ] milk` as a box, but a tick on its
card changed only the page (`chat.js` ticks any drawn box in place) and was
gone on the next draw. `static/js/markdown/taskTicks.js` finds the line that
drew a box by asking the renderer itself: each candidate line is flipped, the
text is drawn again, and the line is the one whose flip changes that box and
no other. So a `- [ ]` inside a code block, a quote or a math block is never
the line ticked, and nothing here can drift from `mdToHtml`.

Driven under node against the real renderer:

  * ticking box n changes the one character of the line that drew it, in
    plain, nested and numbered lists, past a fenced `- [ ]`, a quoted one and
    one in a math block, and only on lines the renderer draws as boxes;
  * a box no single line draws leaves the text alone;
  * a card draws the start of a long note: the line found there is ticked in
    the whole note only when both read the same up to the cut;
  * a read-only note (shared with someone who can only read it) draws its
    boxes as pictures, so no click changes the page.

And read, for the wiring in `notes.js`: the card ticks and saves with the
text it was ticked from as its base (`B2490`), the phone's reading view ticks
into the form's text, and select mode and dragging leave a box alone.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.js_source import js_function
from tests.helpers.markdown_harness import harness_import

ROOT = Path(__file__).resolve().parents[1]
NOTES_JS = (ROOT / "static/js/notes.js").read_text(encoding="utf-8")
TICKS_URL = (ROOT / "static/js/markdown/taskTicks.js").as_uri()
node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = harness_import("loadMarkdown") + f"import T from '{TICKS_URL}';\n" + r"""
const md = await loadMarkdown();
const draw = (s) => md.mdToHtml(s, { shortcodes: false });
const out = {};
const t = (src, n) => { const r = T.tickBox(src, n, draw); return r && r.text; };

out.plain0 = t('- [ ] milk\n- [x] eggs', 0);
out.plain1 = t('- [ ] milk\n- [x] eggs', 1);
out.plainDone = T.tickBox('- [ ] milk\n- [x] eggs', 0, draw).done;
out.nested = t('1. [ ] pack\n   - [ ] socks\n   - [x] shoes\n2) [ ] go', 1);
out.numbered = t('1. [ ] pack\n   - [ ] socks\n   - [x] shoes\n2) [ ] go', 3);
const tricky = 'Plan\n\n```\n- [ ] not a box\n```\n\n> - [ ] quoted\n\n$$\n- [ ] maths\n$$\n\n- [ ] real one\n* [X] real two';
out.trickyBoxes = T.boxStates(draw(tricky));
out.tricky0 = t(tricky, 0);
out.tricky1 = t(tricky, 1);
out.crlf = t('- [ ] a\n- [ ] b\r\n- [ ] c', 1);
out.outOfRange = T.tickBox('- [ ] a', 3, draw);
out.noBoxes = T.tickBox('just words', 0, draw);
out.lineFor = T.lineForBox('x\n\n- [ ] a\n- [ ] b', 1, draw);

const full = 'Groceries\n\n- [ ] milk\n- [ ] a very long line about bread and butter';
const shown = full.slice(0, 40) + '…';
const line = T.lineForBox(shown, 1, draw);
out.cutLine = line;
out.cut = T.tickLineOf(full, shown, line);
out.cutChanged = T.tickLineOf('Groceries\n\n- [ ] milk\n- [ ] something else', shown, line);
out.cutNotTask = T.tickLineOf(full, shown, 0);

out.flip = [T.flipTaskLine('  - [ ] a'), T.flipTaskLine('- [x] a'), T.flipTaskLine('- [X] a'), T.flipTaskLine('plain')];
out.isTask = ['- [ ] a', '+ [x] a', '10) [ ] a', '-[ ] a', '- [] a', '- [ ]a'].map(T.isTaskLine);

const readOnly = new Function('_noteHtml', 's', __READONLY__).bind(null, draw);
out.readOnly = readOnly('- [ ] a\n- [x] b');
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def ticks():
    fn = js_function(NOTES_JS, "function _noteHtmlReadOnly")   # the body, run with (_noteHtml, s)
    script = SCRIPT.replace("__READONLY__", json.dumps(fn))
    proc = subprocess.run(["node", "--input-type=module", "-e", script],
                          cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


@node
def test_ticking_a_box_changes_only_its_line(ticks):
    assert ticks["plain0"] == "- [x] milk\n- [x] eggs"
    assert ticks["plain1"] == "- [ ] milk\n- [ ] eggs"
    assert ticks["plainDone"] is True


@node
def test_nested_and_numbered_boxes_tick_their_own_lines(ticks):
    assert ticks["nested"] == "1. [ ] pack\n   - [x] socks\n   - [x] shoes\n2) [ ] go"
    assert ticks["numbered"] == "1. [ ] pack\n   - [ ] socks\n   - [x] shoes\n2) [x] go"


@node
def test_a_box_in_code_a_quote_or_maths_is_never_the_line_ticked(ticks):
    assert ticks["trickyBoxes"] == [False, True]
    assert ticks["tricky0"].endswith("- [x] real one\n* [X] real two")
    assert "- [ ] not a box" in ticks["tricky0"]
    assert "> - [ ] quoted" in ticks["tricky0"]
    assert "- [ ] maths" in ticks["tricky0"]
    assert ticks["tricky1"].endswith("- [ ] real one\n* [ ] real two")


@node
def test_the_renderer_decides_which_lines_are_boxes(ticks):
    # The renderer draws a line ending in a Windows line end as a paragraph,
    # not a box, so the second box drawn is the third line; the line end of
    # the one between is left as it was.
    assert ticks["crlf"] == "- [ ] a\n- [ ] b\r\n- [x] c"


@node
def test_a_box_no_line_draws_leaves_the_text_alone(ticks):
    assert ticks["outOfRange"] is None
    assert ticks["noBoxes"] is None
    assert ticks["lineFor"] == 3


@node
def test_a_card_cut_short_ticks_the_same_line_of_the_whole_note(ticks):
    assert ticks["cutLine"] == 3
    assert ticks["cut"]["text"] == "Groceries\n\n- [ ] milk\n- [x] a very long line about bread and butter"
    assert ticks["cut"]["line"] == 3
    assert ticks["cutChanged"] is None
    assert ticks["cutNotTask"] is None


@node
def test_only_a_real_task_line_flips(ticks):
    assert ticks["flip"] == ["  - [x] a", "- [ ] a", "- [ ] a", "plain"]
    assert ticks["isTask"] == [True, True, True, False, False, False]


@node
def test_a_note_you_can_only_read_draws_boxes_you_cannot_press(ticks):
    html = ticks["readOnly"]
    assert 'role="checkbox"' not in html
    assert html.count('class="task-check" role="img"') == 2
    assert 'aria-label="Not done"' in html and 'aria-label="Done"' in html
    assert "task-done" in html


def test_the_card_ticks_and_saves_against_the_text_it_ticked():
    tick = js_function(NOTES_JS, "async function _tickCardBox")
    assert "lineForBox(shown, n, _noteHtml)" in tick
    assert "tickLineOf(before, shown, line)" in tick
    assert re.search(r"_saveNote\(\{ id: note\.id, content: ticked\.text \}, \{ base: \{ content: before \} \}\)", tick)
    assert "err.stale" in tick and "err.current" in tick
    assert "_notePreviewText(note)" in tick
    # The card draws the same start of the note the tick reads.
    assert "const preview = _notePreviewText(note);" in NOTES_JS
    assert "from './markdown/taskTicks.js'" in NOTES_JS


def test_the_card_preview_hands_a_box_to_the_tick_outside_select_mode():
    i = NOTES_JS.index("body.querySelectorAll('.note-content-preview').forEach(el => {")
    block = NOTES_JS[i:i + 1600]
    assert "!_selectMode && e.target.closest('.task-check[role=\"checkbox\"]')" in block
    assert "_tickCardBox(el.closest('.note-card'), box)" in block
    assert "addEventListener('keydown'" in block
    # Dragging and the long-press sorter leave a box alone.
    assert "e.target.closest('.note-checkbox, .task-check, .note-card-x" in NOTES_JS
    assert "const _selectorSkip = '.note-checkbox, .task-check," in NOTES_JS


def test_the_reading_view_ticks_into_the_forms_text():
    fs = js_function(NOTES_JS, "function _openMobileFullscreenEdit")
    # It ticks the copy it drew, never text read back out of the page.
    assert "let readerText = note.content || ''" in fs
    assert "tickBox(readerText, n, _noteHtml)" in fs
    assert "ta.value = readerText;" in fs
    assert "ta.dispatchEvent(new Event('input', { bubbles: true }))" in fs
    assert "reader.innerHTML = _noteHtml(readerText)" in fs
    assert "tickBox(ta.value" not in fs


def test_shared_notes_you_only_read_use_the_read_only_drawing():
    assert "${_noteHtmlReadOnly(String(n.content || '').slice(0, 400))}" in NOTES_JS
    assert "note-shared-read\">${_noteHtmlReadOnly(note.content || '')}" in NOTES_JS
