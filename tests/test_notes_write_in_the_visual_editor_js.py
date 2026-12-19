# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2490` — a note is written in the documents' Visual editor.

`static/js/noteEditor.js` puts `mdLiveEditor.js` (the documents window's
Visual view) in place of a note's textarea and keeps the two the same with
`mirrorTextarea`, so the form's Save, draft autosave, hashtag pull-out and
Note/Todo switch go on reading the textarea. Cards and the phone's reading
view draw the text with the renderer the chat and documents use.

Driven under node, not read:

  * the editor core takes extra extensions, and the note's own look and
    placeholder build into a real `EditorState` from the shipped bundle;
  * `attachNoteEditor` (against a stand-in editor module, so every call is
    seen) hands the editor the textarea's text, mirrors only while its box is
    on the page, hides the textarea, moves the focus and the caret across,
    attaches once, and leaves the textarea alone when it left the page first
    or the editor did not load;
  * `noteBase` is what a save sends as the version the form opened, and
    `draftFromSave` turns a refused save back into the form's draft.

And read, for the wiring in `notes.js`: the form, the Note/Todo switch, the
card, the reader and the save each use those pieces.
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
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

BUNDLE_SCRIPT = r"""
import * as cm from './cm.js';
import * as L from './mdLiveEditor.js';
import N from './noteEditor.js';
const out = {};
const marker = cm.state.StateField.define({ create: () => 'note', update: (v) => v });
const st = cm.state.EditorState.create({
  doc: '# Shopping\n- [ ] milk',
  extensions: L.liveExtensions(cm, { extensions: [marker, cm.view.placeholder('Take a note...'), N.noteTheme(cm)] }),
});
out.marker = st.field(marker, false);
out.doc = st.doc.toString();
const plain = cm.state.EditorState.create({ doc: 'x', extensions: L.liveExtensions(cm) });
out.plainHasMarker = plain.field(marker, false) ?? null;
console.log(JSON.stringify(out));
"""

STUB_EDITOR = r"""
export const calls = [];
export async function loadCM() {
  if (globalThis.__failLoad) throw new Error('no bundle');
  return { view: { placeholder: (t) => ({ placeholder: t }), EditorView: { theme: (x) => x } }, state: { Prec: { high: (x) => x } } };
}
export function liveBlocks(draw) { return { blocksFrom: draw }; }
export function createMdLiveEditor(cm, host, opts) {
  calls.push(['create', host.className, opts.text, !!opts.blocks, opts.extensions.length, opts.extensions[0]]);
  const live = { selected: null, focused: false,
    select(a, h) { this.selected = [a, h]; }, focus() { this.focused = true; } };
  globalThis.__opts = opts;
  return live;
}
export function mirrorTextarea(ta, live, { isOn }) {
  calls.push(['mirror']);
  globalThis.__isOn = isOn;
  return { fromEditor(t) { calls.push(['fromEditor', t]); }, selectionFromEditor(a, h) { calls.push(['sel', a, h]); } };
}
"""

ATTACH_SCRIPT = r"""
import * as stub from './mdLiveEditor.js';
import N from './noteEditor.js';
const out = {};
function makeDoc() {
  const doc = { activeElement: null,
    createElement: (tag) => ({ tag, className: '', isConnected: true }) };
  return doc;
}
function makeArea(doc, { value = 'a **b**', connected = true, focused = false, sel = [3, 5] } = {}) {
  const classes = new Set();
  const ta = { value, isConnected: connected, ownerDocument: doc, selectionStart: sel[0], selectionEnd: sel[1],
    classList: { add: (c) => classes.add(c), has: (c) => classes.has(c) },
    getAttribute: (n) => n === 'placeholder' ? 'Take a note...' : null,
    inserted: [], insertAdjacentElement(where, el) { this.inserted.push([where, el.className]); this.host = el; } };
  if (focused) doc.activeElement = ta;
  return { ta, classes };
}
const draw = () => {};

// A textarea with focus and a caret: the editor takes its text, the caret and the focus.
const d1 = makeDoc();
const { ta, classes } = makeArea(d1, { focused: true });
const live = await N.attachNoteEditor(ta, { draw });
out.created = stub.calls.find((c) => c[0] === 'create');
out.mirrored = stub.calls.some((c) => c[0] === 'mirror');
out.inserted = ta.inserted;
out.hidden = classes.has(N.NOTE_MIRRORED_CLASS);
out.caret = live.selected;
out.focused = live.focused;
out.onWhileHostOn = globalThis.__isOn();
ta.host.isConnected = false;
out.onAfterHostGone = globalThis.__isOn();
// An edit in the editor reaches the textarea through the mirror.
globalThis.__opts.onChange('a **b** c');
out.fromEditor = stub.calls.filter((c) => c[0] === 'fromEditor');
// Attached once.
stub.calls.length = 0;
const again = await N.attachNoteEditor(ta, { draw });
out.secondIsSame = again === live;
out.secondCalls = stub.calls.length;

// Without focus, the focus is left where it was.
const d2 = makeDoc();
const two = makeArea(d2, { focused: false });
const live2 = await N.attachNoteEditor(two.ta, { draw });
out.unfocusedCaret = live2.selected;
out.unfocusedFocus = live2.focused;

// A textarea already gone from the page is left alone.
stub.calls.length = 0;
const gone = makeArea(makeDoc(), { connected: false });
out.goneResult = await N.attachNoteEditor(gone.ta, { draw });
out.goneCalls = stub.calls.length;
out.goneHidden = gone.classes.has(N.NOTE_MIRRORED_CLASS);

out.nothing = await N.attachNoteEditor(null);

// The version a save sends, and a refused save as a draft.
out.base = N.noteBase({ id: 'n1', title: 'Groceries', content: null, color: 'red',
  items: [{ id: 'i1', text: 'milk', done: 1, agent_status: 'running' }, { text: null }] });
out.baseNew = N.noteBase({ title: 'x' });
out.draft = N.draftFromSave({ id: 'n1', title: 'T', content: 'mine', note_type: 'note', color: null,
  label: 'home reminder', due_date: null, repeat: 'none', sort_order: -4, image_url: null }, 42);
console.log(JSON.stringify(out));
"""

LOAD_FAIL_SCRIPT = r"""
globalThis.__failLoad = true;
const N = (await import('./noteEditor.js')).default;
const classes = new Set();
const ta = { value: 'x', isConnected: true, ownerDocument: { activeElement: null },
  classList: { add: (c) => classes.add(c) }, insertAdjacentElement() { throw new Error('touched'); } };
const warn = console.warn; console.warn = () => {};
const r = await N.attachNoteEditor(ta, {});
console.warn = warn;
console.log(JSON.stringify({ result: r, hidden: classes.size }));
"""


DRAW_SCRIPT = harness_import("loadMarkdown") + r"""
const md = await loadMarkdown();
const el = { innerHTML: '', querySelectorAll: () => [], querySelector: () => null };
await md.drawLiveBlock('table', '| a | b |\n|---|---|\n| 1 | 2 |', el);
console.log(JSON.stringify({ html: el.innerHTML, onModule: md.default.drawLiveBlock === md.drawLiveBlock }));
"""


def _run(d: Path, name: str, script: str):
    (d / name).write_text(script, encoding="utf-8")
    proc = subprocess.run(["node", name], cwd=d, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    d = tmp_path_factory.mktemp("notelive")
    shutil.copy(ROOT / "static/lib/codemirror/codemirror.min.js", d / "cm.js")
    shutil.copy(ROOT / "static/js/mdLiveEditor.js", d / "mdLiveEditor.js")
    shutil.copy(ROOT / "static/js/noteEditor.js", d / "noteEditor.js")
    shutil.copy(ROOT / "static/js/codeFeel.js", d / "codeFeel.js")
    src = (ROOT / "static/js/codeEditor.js").read_text(encoding="utf-8")
    (d / "codeEditor.js").write_text(
        src.replace("'/static/lib/codemirror/codemirror.min.js'", "'./cm.js'"), encoding="utf-8")
    return _run(d, "run.mjs", BUNDLE_SCRIPT)


@pytest.fixture(scope="module")
def attach(tmp_path_factory):
    d = tmp_path_factory.mktemp("noteattach")
    shutil.copy(ROOT / "static/js/noteEditor.js", d / "noteEditor.js")
    (d / "mdLiveEditor.js").write_text(STUB_EDITOR, encoding="utf-8")
    return _run(d, "run.mjs", ATTACH_SCRIPT)


@pytest.fixture(scope="module")
def load_fail(tmp_path_factory):
    d = tmp_path_factory.mktemp("notefail")
    shutil.copy(ROOT / "static/js/noteEditor.js", d / "noteEditor.js")
    (d / "mdLiveEditor.js").write_text(STUB_EDITOR, encoding="utf-8")
    return _run(d, "run.mjs", LOAD_FAIL_SCRIPT)


def test_the_editor_core_takes_a_notes_own_extensions(bundle):
    assert bundle["marker"] == "note"
    assert bundle["doc"] == "# Shopping\n- [ ] milk"
    assert bundle["plainHasMarker"] is None


def test_the_editor_takes_the_textareas_text_caret_and_focus(attach):
    create = attach["created"]
    assert create[1] == "note-md-live"
    assert create[2] == "a **b**"
    assert create[3] is True            # tables, formulas, diagrams drawn
    assert create[4] == 2               # placeholder + the note's look
    assert create[5] == {"placeholder": "Take a note..."}
    assert attach["mirrored"] is True
    assert attach["inserted"] == [["afterend", "note-md-live"]]
    assert attach["hidden"] is True
    assert attach["caret"] == [3, 5]
    assert attach["focused"] is True


def test_the_mirror_runs_only_while_the_editor_is_on_the_page(attach):
    assert attach["onWhileHostOn"] is True
    assert attach["onAfterHostGone"] is False
    assert attach["fromEditor"] == [["fromEditor", "a **b** c"]]


def test_a_note_gets_one_editor(attach):
    assert attach["secondIsSame"] is True
    assert attach["secondCalls"] == 0


def test_focus_is_moved_only_from_a_focused_textarea(attach):
    assert attach["unfocusedCaret"] is None
    assert attach["unfocusedFocus"] is False


def test_a_textarea_gone_or_an_editor_that_did_not_load_leaves_the_text_box(attach, load_fail):
    assert attach["goneResult"] is None
    assert attach["goneCalls"] == 0
    assert attach["goneHidden"] is False
    assert attach["nothing"] is None
    assert load_fail == {"result": None, "hidden": 0}


def test_the_version_a_save_sends_is_what_the_editor_writes_over(attach):
    assert attach["base"] == {
        "title": "Groceries", "content": "",
        "items": [{"text": "milk", "done": True}, {"text": "", "done": False}],
    }
    assert attach["baseNew"] is None


def test_a_refused_save_becomes_the_notes_draft(attach):
    assert attach["draft"] == {
        "_ts": 42, "note_type": "note", "color": "", "title": "T", "label": "home reminder",
        "due_date": None, "repeat": "none", "content": "mine",
    }


def test_documents_and_notes_draw_blocks_with_one_function():
    proc = subprocess.run(["node", "--input-type=module", "-e", DRAW_SCRIPT],
                          cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert proc.returncode == 0, proc.stderr
    out = json.loads(proc.stdout.strip().splitlines()[-1])
    assert "<table" in out["html"] and "<td" in out["html"]
    assert out["onModule"] is True
    doc_js = (ROOT / "static/js/document.js").read_text(encoding="utf-8")
    assert "blocks: mod.liveBlocks(markdownModule.drawLiveBlock)," in doc_js
    assert "_drawMdBlock" not in doc_js


# ── the wiring in notes.js ───────────────────────────────────────────────────


def test_notes_import_the_shared_renderer_and_the_editor():
    assert "import markdownModule from './markdown.js';" in NOTES_JS
    assert re.search(r"import \{ attachNoteEditor, noteBase, draftFromSave\b[^}]*\} from './noteEditor\.js';", NOTES_JS)


def test_the_form_and_the_note_todo_switch_put_the_editor_in():
    form = js_function(NOTES_JS, "function _buildForm")
    assert form.count("_attachLiveEditor(") == 2
    assert "_attachLiveEditor(bodyEl.querySelector('.note-form-content'))" in form
    helper = js_function(NOTES_JS, "function _attachLiveEditor")
    assert "markdownModule.drawLiveBlock" in helper


def test_cards_and_the_reader_draw_markdown_and_links_open():
    render = js_function(NOTES_JS, "function _renderNotes")
    assert "note-content-preview note-md\">${_noteHtml(preview)}" in render
    assert "_linkify(preview)" not in render
    phone = js_function(NOTES_JS, "function _openMobileFullscreenEdit")
    assert "reader.innerHTML = _noteHtml(note.content || '')" in phone
    assert "form.classList.add('note-form-reading')" in phone
    assert "form.classList.remove('note-form-reading')" in phone
    cards = js_function(NOTES_JS, "function _bindCardEvents")
    assert "if (e.target.closest('a[href]')) return;" in cards
    assert "{ shortcodes: false }" in js_function(NOTES_JS, "function _noteHtml")


def test_a_save_sends_the_opened_version_and_keeps_a_refused_one():
    form = js_function(NOTES_JS, "function _buildForm")
    assert "const _base = isEdit ? noteBase(_notes.find(n => n.id === note.id)) : null;" in form
    assert "_saveNote(payload, { base: _base })" in form
    assert "localStorage.setItem(_draftKey(note.id), JSON.stringify(draftFromSave(payload)))" in form
    save = js_function(NOTES_JS, "async function _saveNote")
    assert "res.status === 409" in save
    assert "err.stale = true" in save


def test_the_editor_box_hides_the_textarea_and_waits_behind_the_reader():
    assert ".note-form-content.note-form-content--live { display: none; }" in CSS
    assert ".note-form-reading .note-md-live { display: none; }" in CSS
    assert ":is(.doc-md-live, .note-md-live) div.cm-md-drawn {" in CSS
