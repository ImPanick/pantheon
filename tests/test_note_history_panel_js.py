# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2491` — the note form's History panel.

An open note has a History control (`_wireNoteHistory` in `notes.js`). It
lists the note's kept versions, newest first, named for the edit that
replaced each one (`versionWho` in `noteEditor.js`) with a line of its words
(`versionPreview`), and a Restore on each. The newest, when the assistant's
edit replaced it, reads Undo. A press asks first, puts the version back,
drops the form's draft and draws the note again; on the phone it closes the
full-screen editor.

Driven under node: the two helpers from the shipped module, and
`_wireNoteHistory` itself, cut from `notes.js` and run against a stand-in
form, `fetch` and `uiModule`.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.helpers.esc_stub import esc_source
from tests.helpers.js_source import js_function

ROOT = Path(__file__).resolve().parents[1]
NOTES_JS = (ROOT / "static/js/notes.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _node(script: str) -> dict:
    proc = subprocess.run(["node", "--input-type=module", "-e", script],
                          cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def test_a_version_is_named_for_the_edit_that_replaced_it_and_shown_in_a_line():
    out = _node(r"""
import { versionWho, versionPreview } from './static/js/noteEditor.js';
console.log(JSON.stringify({
  agent: versionWho('agent'), restore: versionWho('restore'), user: versionWho('user'), none: versionWho(undefined),
  text: versionPreview({ title: 'Plan', content: 'line one\n\n  line two' }),
  list: versionPreview({ title: '', content: '', items: [{ text: 'milk', done: true }, { text: 'eggs' }] }),
  empty: versionPreview({ title: '', content: null, items: [] }),
  long: versionPreview({ title: 'x', content: 'word '.repeat(100) }, 40),
}));
""")
    assert out["agent"] == "Before the assistant's edit"
    assert out["restore"] == "Before a version was put back"
    assert out["user"] == out["none"] == "Before your edit"
    assert out["text"] == "Plan · line one line two"
    assert out["list"] == "☑ milk  ☐ eggs"
    assert out["empty"] == "(empty)"
    assert len(out["long"]) <= 40 and out["long"].endswith("…")


PANEL_SCRIPT = r"""
import { versionWho, versionPreview } from './static/js/noteEditor.js';
const SRC = %s;
const log = { fetches: [], cleared: [], rendered: 0, closed: [], toasts: [], asked: [] };
function el(cls) {
  const e = { className: cls || '', attrs: {}, children: [], listeners: {}, innerHTML: '', removed: false,
    setAttribute(k, v) { this.attrs[k] = v; }, getAttribute(k) { return this.attrs[k]; },
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f); },
    appendChild(c) { this.children.push(c); c.parent = this; return c; },
    remove() { this.removed = true; },
    closest(sel) { return sel === '.note-fullscreen-overlay' && this.inOverlay ? {} : null; },
    querySelector(sel) { return sel === '.note-form-history-btn' ? btn : null; } };
  return e;
}
const btn = el('note-form-history-btn');
const form = el('note-form');
form.inOverlay = %s;
const document = { createElement: () => el() };
const versions = [
  { id: 'v2', source: 'agent', title: 'Trip', content: 'pack <b>light</b>', items: [], created_at: '2026-12-09T20:00:00Z' },
  { id: 'v1', source: 'user', title: 'Trip', content: 'pack', items: [], created_at: '2026-12-09T19:00:00Z' },
];
const restored = { id: 'n1', title: 'Trip', content: 'pack <b>light</b>' };
async function fetch(url, opts = {}) {
  log.fetches.push([opts.method || 'GET', url]);
  if (url.endsWith('/versions')) return { ok: true, json: async () => ({ versions }) };
  return { ok: true, json: async () => restored };
}
const API_BASE = '';
let _notes = [{ id: 'n1', title: 'Trip', content: 'old' }];
const uiModule = { styledConfirm: async (q, o) => { log.asked.push([q, o.confirmText]); return true; },
  showToast: (m) => log.toasts.push(m), showError: (m) => log.toasts.push('error: ' + m) };
/*ESC*/
const _attrEscRaw = (s) => _esc(s).replace(/'/g, '&#39;');
const _clearDraft = (id) => log.cleared.push(id);
const _renderNotes = () => { log.rendered++; };
const _closeMobileFullscreenEdit = (o) => log.closed.push(o);
const _wireNoteHistory = new Function('document', 'fetch', 'API_BASE', 'uiModule', '_esc', '_attrEscRaw', '_clearDraft',
  '_renderNotes', '_closeMobileFullscreenEdit', 'versionWho', 'versionPreview', 'getNotes', 'setNote',
  SRC.replace(/_notes\.findIndex/g, 'getNotes().findIndex').replace(/_notes\[i\] = updated/g, 'setNote(i, updated)')
  + '\nreturn _wireNoteHistory;')(document, fetch, API_BASE, uiModule, _esc, _attrEscRaw, _clearDraft, _renderNotes,
  _closeMobileFullscreenEdit, versionWho, versionPreview, () => _notes, (i, v) => { _notes[i] = v; });
_wireNoteHistory(form, 'n1');
await btn.listeners.click[0]();
const panel = form.children[0];
const html = panel.innerHTML;
const expanded = btn.attrs['aria-expanded'];
await panel.listeners.click[0]({ target: { closest: () => ({ dataset: { vid: 'v2', label: 'Undo' } }) } });
await new Promise((r) => setTimeout(r, 0));
console.log(JSON.stringify({ html, expanded, log, note: _notes[0], label: panel.attrs['aria-label'] }));
"""


def _drive_panel(in_overlay: bool) -> dict:
    src = "function _wireNoteHistory(form, noteId) " + js_function(NOTES_JS, "function _wireNoteHistory(form, noteId)")
    script = PANEL_SCRIPT % (json.dumps(src), "true" if in_overlay else "false")
    return _node(script.replace("/*ESC*/", esc_source("_esc")))   # `B874`: the shipped escaper


def test_the_panel_lists_the_versions_newest_first_and_the_assistants_edit_reads_undo():
    out = _drive_panel(False)
    html = out["html"]
    assert out["expanded"] == "true" and out["label"] == "Earlier versions of this note"
    # The shipped escaper writes the apostrophe as `&#39;` in the markup.
    assert html.index("Before the assistant&#39;s edit") < html.index("Before your edit")
    assert 'data-vid="v2" data-label="Undo">Undo</button>' in html
    assert 'data-vid="v1" data-label="Restore">Restore</button>' in html
    assert "<b>" not in html and "pack &lt;b&gt;light&lt;/b&gt;" in html, "a version's words are escaped"


def test_undo_asks_puts_the_version_back_drops_the_draft_and_draws_the_note_again():
    out = _drive_panel(False)
    log = out["log"]
    assert log["asked"] and log["asked"][0][1] == "Undo"
    assert ["POST", "/api/notes/n1/versions/v2/restore"] in log["fetches"]
    assert log["cleared"] == ["n1"] and log["rendered"] == 1
    assert out["note"]["content"] == "pack <b>light</b>"
    assert log["toasts"] == ["The assistant's edit is undone"]
    assert log["closed"] == []


def test_on_the_phone_a_restore_closes_the_full_screen_editor():
    out = _drive_panel(True)
    assert out["log"]["closed"] == [{"save": False}]


def test_the_control_is_on_an_open_note_only_and_its_panel_is_styled():
    form_src = js_function(NOTES_JS, "function _buildForm(note = null)")
    assert "note-form-history-btn" in form_src
    i = form_src.index("note-form-history-btn")
    assert form_src.rfind("${isEdit ? `", 0, i) > form_src.rfind("` : ''}", 0, i), "edit mode only"
    assert "if (isEdit) _wireNoteHistory(form, note.id);" in form_src
    assert "import { attachNoteEditor, noteBase, draftFromSave, versionWho, versionPreview } from './noteEditor.js';" in NOTES_JS
    panel = js_function(NOTES_JS, "function _wireNoteHistory(form, noteId)")
    assert not re.search(r'="\$\{_esc\(', panel), "a value in an attribute is escaped for an attribute (_attrEscRaw)"
    for sel in (".note-history {", ".note-history-row {", ".note-history-preview {"):
        assert sel in CSS
