# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2492` — sharing a note, in the page.

The owner's note form has a Share control (`_wireNoteShare` in `notes.js`):
who has the note and what each may do, a role to change or a share to take
back, and a name and a role to share it with one more account. Notes shared
with the person show after their own under "Shared with you"
(`_renderSharedInto`), each opening in its own dialog (`_openSharedNote`); a
viewer reads it, an editor changes its words and saves them with the copy
the dialog opened as `base`, so a change made meanwhile is not written over
unseen.

Driven under node: `sharedLine` and `sharedSavePayload` from the shipped
module, and `_wireNoteShare` cut from `notes.js` and run against a stand-in
form and `fetch`. Read: the wiring of the section and the dialog.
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


def test_a_shared_note_says_whose_it_is_and_saves_its_words_with_the_copy_it_opened():
    out = _node(r"""
import { sharedLine, sharedSavePayload } from './static/js/noteEditor.js';
const text = { id: 'n1', title: 'Trip', content: 'pack', items: null, shared: { owner: 'ann', role: 'editor' } };
const list = { id: 'n2', title: 'Shop', content: '', items: [{ text: 'milk', done: false }],
               shared: { owner: 'ann', role: 'viewer' } };
console.log(JSON.stringify({
  edit: sharedLine(text), read: sharedLine(list), none: sharedLine({}),
  t: sharedSavePayload(text, { title: ' Trip to Lisbon ', content: 'pack light' }),
  l: sharedSavePayload(list, { title: 'Shop', items: [{ text: 'milk', done: true }, { text: '  ', done: false }] }),
}));
""")
    assert out["edit"] == "Shared by ann · you can edit it"
    assert out["read"] == "Shared by ann · you can read it"
    assert out["none"] == "Shared by Someone · you can read it"
    assert out["t"]["payload"] == {"id": "n1", "title": "Trip to Lisbon", "content": "pack light"}
    assert out["t"]["base"] == {"title": "Trip", "content": "pack", "items": []}
    assert out["l"]["payload"] == {"id": "n2", "title": "Shop", "items": [{"text": "milk", "done": True}]}
    assert out["l"]["base"]["items"] == [{"text": "milk", "done": False}]


SHARE_SCRIPT = r"""
const SRC = %s;
const log = { fetches: [], toasts: [], errors: [] };
const fields = { '.note-share-name': { value: ' bo ' }, '.note-share-role': { value: 'editor' } };
function el(cls) {
  return { className: cls || '', attrs: {}, children: [], listeners: {}, innerHTML: '',
    setAttribute(k, v) { this.attrs[k] = v; },
    addEventListener(t, f) { (this.listeners[t] ||= []).push(f); },
    appendChild(c) { this.children.push(c); return c; }, remove() {},
    querySelector(sel) { return sel === '.note-form-share-btn' ? btn : (fields[sel] || null); } };
}
const btn = el('note-form-share-btn');
const form = el('note-form');
const document = { createElement: () => el() };
let shares = [{ id: 's1', invitee: 'cy', role: 'viewer' }];
async function fetch(url, opts = {}) {
  log.fetches.push([opts.method || 'GET', url, opts.body ? JSON.parse(opts.body) : null]);
  if ((opts.method || 'GET') === 'POST') {
    const b = JSON.parse(opts.body);
    if (b.invitee === 'nobody') return { ok: false, json: async () => ({ detail: 'There is no account named “nobody” on this Pantheon.' }) };
    shares = [...shares, { id: 's2', invitee: b.invitee, role: b.role }];
    return { ok: true, json: async () => ({ id: 's2' }) };
  }
  if (opts.method === 'DELETE') { shares = shares.filter(s => !url.endsWith(s.id)); return { ok: true, json: async () => ({ ok: true }) }; }
  return { ok: true, json: async () => ({ shares }) };
}
const API_BASE = '';
const _notes = [{ id: 'n1' }];
const uiModule = { showToast: (m) => log.toasts.push(m), showError: (m) => log.errors.push(m) };
/*ESC*/
const _attrEscRaw = (s) => _esc(s).replace(/'/g, '&#39;');
// `B2552`: the name box offers people as you type; here it only has to be called.
const offered = [];
const offerPeople = (input) => { offered.push(input); };
const make = new Function('document', 'fetch', 'API_BASE', 'uiModule', '_esc', '_attrEscRaw', '_notes', 'offerPeople',
  SRC + '\nreturn _wireNoteShare;');
const wire = make(document, fetch, API_BASE, uiModule, _esc, _attrEscRaw, _notes, offerPeople);
wire(form, 'n1');
await btn.listeners.click[0]();
const panel = form.children[0];
const first = panel.innerHTML;
const click = (cls, row) => panel.listeners.click[0]({ target: { closest: (sel) => sel === cls
  ? { closest: () => row, dataset: {} } : null } });
await click('.note-share-add');
const afterAdd = panel.innerHTML;
fields['.note-share-name'].value = 'nobody';
await click('.note-share-add');
const row = { dataset: { shareId: 's1' }, querySelector: () => ({ textContent: 'cy' }) };
await panel.listeners.click[0]({ target: { closest: (sel) => sel === '.note-share-remove' ? { closest: () => row } : null } });
console.log(JSON.stringify({ first, afterAdd, after: panel.innerHTML, log, count: _notes[0].shared_count,
  expanded: btn.attrs['aria-expanded'], offered: offered.length }));
"""


def test_the_share_panel_lists_adds_refuses_in_the_servers_words_and_takes_back():
    src = "async function _noteShareCall(url, opts = {}) " + js_function(
        NOTES_JS, "async function _noteShareCall(url, opts = {})")
    src += "\nfunction _wireNoteShare(form, noteId) " + js_function(NOTES_JS, "function _wireNoteShare(form, noteId)")
    out = _node((SHARE_SCRIPT % json.dumps(src)).replace("/*ESC*/", esc_source("_esc")))   # `B874`
    assert out["expanded"] == "true"
    assert out["offered"] >= 1, "the name box offers people (`B2552`)"
    assert 'data-share-id="s1"' in out["first"] and "cy" in out["first"]
    posts = [f for f in out["log"]["fetches"] if f[0] == "POST"]
    assert posts[0] == ["POST", "/api/notes/n1/shares", {"invitee": "bo", "role": "editor"}], "the name is trimmed"
    assert 'data-share-id="s2"' in out["afterAdd"]
    assert out["log"]["errors"] == ["There is no account named “nobody” on this Pantheon."]
    assert ["DELETE", "/api/notes/n1/shares/s1", None] in out["log"]["fetches"]
    assert 'data-share-id="s1"' not in out["after"]
    assert out["count"] == 1, "the card's count follows the list"
    assert out["log"]["toasts"][:2] == ["Shared with bo", "cy no longer has this note"]


def test_the_shared_section_and_dialog_are_wired():
    form = js_function(NOTES_JS, "function _buildForm(note = null)")
    assert "note-form-share-btn" in form and "if (isEdit) _wireNoteShare(form, note.id);" in form
    render = js_function(NOTES_JS, "function _renderNotes()")
    assert render.index("_renderSharedInto(body);") < render.index("_bindCardEvents(body);")
    section = js_function(NOTES_JS, "function _renderSharedInto(body)")
    assert "if (_showingArchived || _activeFilter || _activeLabel || !_sharedNotes.length) return;" in section
    dialog = js_function(NOTES_JS, "function _openSharedNote(note)")
    assert "const canEdit = note.shared?.role === 'editor';" in dialog
    assert "overlay.style.zIndex = String(topPortalZ());" in dialog, "a layer from the window stack, not a new number"
    assert "sharedSavePayload(opened, edited)" in dialog and "_saveNote(payload, { base })" in dialog
    assert "opened = err.current;" in dialog, "a second save replaces the newer copy on purpose"
    fetch = js_function(NOTES_JS, "async function _fetchNotes()")
    assert "if (!archived) _sharedNotes = await _fetchSharedNotes();" in fetch
    for name in ("function _wireNoteShare(form, noteId)", "function _renderSharedInto(body)",
                 "function _openSharedNote(note)", "function _sharedItemsHtml(items, canEdit)"):
        assert not re.search(r'="\$\{_esc\(', js_function(NOTES_JS, name)), f"{name}: attribute values use _attrEscRaw"
    for sel in (".notes-shared-section {", ".notes-shared-card {", ".modal.note-shared-modal {", ".note-card-shared {"):
        assert sel in CSS
