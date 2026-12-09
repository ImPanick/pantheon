# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2490` — a save made from an old copy of a note is refused, not lost.

The note editor sends, with a save, the title, text and checklist it saw when
it opened (`noteBase` in `static/js/noteEditor.js`). When another tab, device
or agent has changed one of those since, `PUT /api/notes/{id}` answers 409
with the newer copy and writes nothing; the editor keeps the person's version
as the note's draft (`tests/test_notes_write_in_the_visual_editor_js.py`).

`src/note_edits.py` decides, and is driven here. The route is read: the
check runs after the ownership check and before anything is written.
"""
import json
import re
from pathlib import Path

from src.note_edits import note_base_is_current

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "routes/note/note_routes.py").read_text(encoding="utf-8")

ITEMS = json.dumps([
    {"id": "a", "text": "milk", "done": False, "agent_status": "running", "agent_session_id": "s1"},
    {"id": "b", "text": "eggs", "done": True},
])
BASE = {"title": "Groceries", "content": "", "items": [
    {"text": "milk", "done": False}, {"text": "eggs", "done": True}]}


def test_an_unchanged_note_is_current():
    assert note_base_is_current("Groceries", None, ITEMS, BASE)


def test_no_base_is_always_current():
    # An older page, an agent, or a one-field change (pin, colour) sends none.
    assert note_base_is_current("Anything", "text", ITEMS, None)
    assert note_base_is_current("Anything", "text", ITEMS, "not a mapping")


def test_a_changed_title_text_or_list_is_stale():
    assert not note_base_is_current("Groceries for Sunday", None, ITEMS, BASE)
    assert not note_base_is_current("Groceries", "bring bags", ITEMS, BASE)
    ticked = json.dumps([{"text": "milk", "done": True}, {"text": "eggs", "done": True}])
    assert not note_base_is_current("Groceries", None, ticked, BASE)
    longer = json.dumps(json.loads(ITEMS) + [{"text": "bread", "done": False}])
    assert not note_base_is_current("Groceries", None, longer, BASE)


def test_an_agents_bookkeeping_on_an_item_does_not_make_the_text_stale():
    busy = json.dumps([
        {"id": "a", "text": "milk", "done": False, "agent_status": "done",
         "agent_session_title": "Find milk", "agent_stream_completed_at": "2026-12-09T22:00:00"},
        {"id": "b", "text": "eggs", "done": True},
    ])
    assert note_base_is_current("Groceries", None, busy, BASE)


def test_spaces_around_a_title_and_a_missing_text_read_alike():
    # The editor trims the title it saves; an empty text is stored as None or "".
    assert note_base_is_current("Groceries", "", ITEMS, {"title": "  Groceries ", "content": None})


def test_only_the_keys_the_base_carries_are_compared():
    assert note_base_is_current("New title", "new text", "not json", {"items": []})
    assert not note_base_is_current("New title", "x", ITEMS, {"title": "Old title"})


def test_the_route_refuses_a_stale_save_before_it_writes():
    model = ROUTES[ROUTES.index("class NoteUpdate"):ROUTES.index("def _note_to_dict")]
    assert re.search(r"^\s+base: Optional\[dict\] = None$", model, re.M)
    route = ROUTES[ROUTES.index("def update_note("):ROUTES.index("def delete_note(")]
    # `B2492`: who may write is settled by `_access` (the owner, or an editor
    # the note is shared with) and `check_fields`; both come before the check.
    owner = route.index("check_fields(access, body.model_fields_set)", route.index("access = _access(db, user, note_id)"))
    check = route.index("if not note_base_is_current(note.title, note.content, note.items, body.base):")
    refuse = route.index('raise HTTPException(409, {"error": "note_changed", "note": _as_seen()})')
    first_write = route.index("_reserve_note_uploads(")
    assert owner < check < refuse < first_write
