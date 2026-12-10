# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2491` — a note keeps its earlier versions, and one can be put back.

Before an edit replaces a note's words (title, text, checklist, kind), the
state it replaces is kept as a `NoteVersion` (`src/note_versions.py`). The
person's own edits are kept at most once every ten minutes, because the
editor saves as they type; every edit the assistant makes is kept, so it can
be undone; a restore keeps what it replaces. A pin, a colour or an agent's
bookkeeping on an item keeps nothing.

The rules are driven here. With SQLAlchemy installed, the store is driven
too, through the agent's `manage_notes` and `keep_note_version` in a fresh
database. The routes are read: the save takes its snapshot before it writes
and keeps the version before it commits; restore and the version list check
the owner; every delete of a note deletes its versions.
"""
import asyncio
import json
import re
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.note_versions import (
    KEEP_PER_NOTE, USER_EDIT_WINDOW, note_snapshot, should_keep, version_to_dict, words_differ,
)

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "routes/note/note_routes.py").read_text(encoding="utf-8")
TOOL = (ROOT / "src/tools/notes.py").read_text(encoding="utf-8")
WIPE = (ROOT / "routes/admin_wipe/admin_wipe_routes.py").read_text(encoding="utf-8")
CAL = (ROOT / "src/tools/calendar.py").read_text(encoding="utf-8")
DB = (ROOT / "core/database.py").read_text(encoding="utf-8")

T0 = datetime(2026, 12, 9, 12, 0, 0)
ITEMS = json.dumps([{"text": "milk", "done": False}, {"text": "eggs", "done": True}])


def _route(name: str) -> str:
    m = re.search(rf"\n    def {name}\(.*?(?=\n    @router|\n    # ---|\n    return router)", ROUTES, re.S)
    assert m, name
    return m.group(0)


# ── the rules ───────────────────────────────────────────────────────────────

def test_a_snapshot_is_the_notes_words_from_a_row_or_a_mapping():
    row = SimpleNamespace(title="Shop", content=None, items=ITEMS, note_type=None, pinned=True)
    assert note_snapshot(row) == {"title": "Shop", "content": None, "items": ITEMS, "note_type": "note"}
    assert note_snapshot({"title": None, "content": "x"})["title"] == ""


def test_only_the_words_make_a_difference():
    a = {"title": "Shop", "content": "", "items": ITEMS, "note_type": "checklist"}
    assert not words_differ(a, dict(a, title=" Shop "))
    assert not words_differ(a, dict(a, content=None))
    busy = json.dumps([{"text": "milk", "done": False, "agent_status": "running"},
                       {"text": "eggs", "done": True, "agent_session_id": "s"}])
    assert not words_differ(a, dict(a, items=busy)), "an agent's bookkeeping on an item"
    assert words_differ(a, dict(a, title="Shopping"))
    assert words_differ(a, dict(a, content="bring bags"))
    assert words_differ(a, dict(a, items=json.dumps([{"text": "milk", "done": True},
                                                      {"text": "eggs", "done": True}])))
    assert words_differ(a, dict(a, note_type="note"))


def test_the_persons_edits_are_kept_once_per_window_and_the_assistants_every_time():
    assert should_keep("user", None, None, T0), "the first version"
    assert not should_keep("user", "user", T0, T0 + timedelta(minutes=3))
    assert should_keep("user", "user", T0, T0 + USER_EDIT_WINDOW)
    assert should_keep("user", "agent", T0, T0 + timedelta(seconds=5)), "after the assistant's edit"
    assert should_keep("agent", "agent", T0, T0 + timedelta(seconds=1))
    assert should_keep("restore", "user", T0, T0 + timedelta(seconds=1))


def test_a_version_reads_as_the_list_shows_it():
    v = SimpleNamespace(id="v1", note_id="n1", title=None, content="hi", note_type=None, source=None,
                        items=json.dumps([{"text": "milk", "done": True, "agent_status": "done"}]),
                        created_at=T0)
    d = version_to_dict(v)
    assert d["items"] == [{"text": "milk", "done": True}]
    assert d["source"] == "user" and d["note_type"] == "note" and d["title"] == ""
    assert d["created_at"] == "2026-12-09T12:00:00Z"


# ── the routes, read ────────────────────────────────────────────────────────

def test_the_save_snapshots_before_it_writes_and_keeps_the_version_before_it_commits():
    body = _route("update_note")
    snap = body.index("before = note_snapshot(note)")
    assert body.index("note_base_is_current(") < snap < body.index("note.title = body.title")
    keep = body.index('keep_note_version(db, note, before, "user")')
    assert keep < body.index("db.commit()")


def test_the_versions_are_listed_and_restored_only_for_the_notes_owner():
    assert '@router.get("/{note_id}/versions")' in ROUTES
    assert '@router.post("/{note_id}/versions/{version_id}/restore")' in ROUTES
    owned = _route("_owned_note")
    assert "note.owner != user" in owned and "404" in owned
    for name in ("list_note_versions", "restore_note_version"):
        assert "_owned_note(db, request, note_id)" in _route(name)
    restore = _route("restore_note_version")
    assert "NoteVersion.note_id == note.id" in restore, "a version of another note is not put back"
    assert restore.index("before = note_snapshot(note)") < restore.index("note.title = v.title")
    assert restore.index('keep_note_version(db, note, before, "restore")') < restore.index("db.commit()")


def test_every_delete_of_a_note_deletes_its_versions():
    delete = _route("delete_note")
    assert delete.index("drop_note_versions(db, note.id)") < delete.index("db.delete(note)")
    # (`B2492` puts the note's shares' delete between the two.)
    then = r"[^\n]*\n(?:\s*drop_note_shares\(db, note\.id\)[^\n]*\n)?\s*db\.delete\(note\)"
    assert re.search(r"drop_note_versions\(db, note\.id\)" + then, TOOL)
    assert re.search(r"drop_note_versions\(db, note\.id\)" + then, CAL)
    assert "db.query(NoteVersion).delete()" in WIPE
    assert WIPE.index("db.query(NoteVersion).delete()") < WIPE.index("db.query(Note).delete()")


def test_versions_carry_the_owner_so_account_export_and_erase_cover_them():
    m = re.search(r"class NoteVersion\(Base\):.*?(?=\nclass )", DB, re.S)
    assert m and '__tablename__ = "note_versions"' in m.group(0)
    assert re.search(r"\n    owner\s+= Column\(String, nullable=True, index=True\)", m.group(0))


def test_the_agents_edits_keep_a_version():
    update = TOOL[TOOL.index('elif action == "update":'):TOOL.index('elif action == "delete":')]
    assert update.index("before = note_snapshot(note)") < update.index("setattr(note, field")
    assert update.index('keep_note_version(db, note, before, "agent")') < update.index("db.commit()")
    toggle = TOOL[TOOL.index('elif action == "toggle_item":'):]
    assert toggle.index("before = note_snapshot(note)") < toggle.index('items[index]["done"] = not')
    assert toggle.index('keep_note_version(db, note, before, "agent")') < toggle.index("db.commit()")


# ── the store, driven ───────────────────────────────────────────────────────

def _isolated():
    pytest.importorskip("sqlalchemy")
    from src.agents import evals as E
    return E


def _tool(E, action, **extra):
    from src.tools.notes import do_manage_notes
    return asyncio.run(do_manage_notes(json.dumps({"action": action, **extra}), owner=E.EVAL_OWNER))


def _versions(db, nid):
    from core.database import NoteVersion
    return (db.query(NoteVersion).filter(NoteVersion.note_id == nid)
            .order_by(NoteVersion.created_at.desc()).all())


def test_the_assistants_edit_and_tick_each_keep_what_they_replaced():
    E = _isolated()
    from core.database import Note
    with E.isolated() as (factory, _data):
        db = factory()
        nid = str(uuid.uuid4())
        db.add(Note(id=nid, owner=E.EVAL_OWNER, title="Packing", note_type="checklist", items=ITEMS))
        db.commit()
        db.close()
        assert _tool(E, "update", id=nid, title="Packing for Lisbon")["exit_code"] == 0
        assert _tool(E, "toggle_item", id=nid, index=0)["exit_code"] == 0
        assert _tool(E, "update", id=nid, pinned=True)["exit_code"] == 0
        db = factory()
        vs = _versions(db, nid)
        assert [v.source for v in vs] == ["agent", "agent"], "a pin keeps nothing"
        titles = sorted(v.title for v in vs)
        assert titles == ["Packing", "Packing for Lisbon"]
        assert all(v.owner == E.EVAL_OWNER for v in vs)
        db.close()
        assert _tool(E, "delete", id=nid)["exit_code"] == 0
        db = factory()
        assert _versions(db, nid) == [], "deleting the note deletes its versions"
        db.close()


def test_the_persons_quick_saves_are_one_version_and_each_note_keeps_at_most_fifty():
    E = _isolated()
    from core.database import Note
    from src.note_versions import keep_note_version
    with E.isolated() as (factory, _data):
        db = factory()
        nid = str(uuid.uuid4())
        note = Note(id=nid, owner=E.EVAL_OWNER, title="Draft", content="one")
        db.add(note)
        db.commit()
        before = note_snapshot(note)
        note.content = "two"
        assert keep_note_version(db, note, before, "user", now=T0) is not None
        before = note_snapshot(note)
        note.content = "three"
        assert keep_note_version(db, note, before, "user", now=T0 + timedelta(minutes=2)) is None
        before = note_snapshot(note)
        assert keep_note_version(db, note, before, "agent", now=T0 + timedelta(minutes=3)) is None, \
            "nothing changed"
        for i in range(KEEP_PER_NOTE + 5):
            before = note_snapshot(note)
            note.content = f"agent {i}"
            keep_note_version(db, note, before, "agent", now=T0 + timedelta(minutes=10 + i))
        db.commit()
        vs = _versions(db, nid)
        assert len(vs) == KEEP_PER_NOTE
        assert vs[-1].content == "agent 4", "the oldest went first"
        db.close()
