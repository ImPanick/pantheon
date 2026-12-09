# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2492` — a note is shared with another account by name.

The owner invites an account as a viewer (reads the note) or an editor
(changes its title, text and checklist). The note stays the owner's: its pin,
colour, tags, reminder, archive and delete are theirs, and so is sharing.
Shares are `design_shares` rows of kind "note" (`src/note_access.py`), so an
account's export and erase cover them from both sides. The assistant has no
way to share: `manage_notes` has no such action and `app_api` refuses every
write under `/api/notes`.

The rules are driven here. With SQLAlchemy installed, the store is driven
too, in a fresh database. The routes are read.
"""
import json
import re
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.design_access import AccessRefused
from src.note_access import NoteAccess, WORD_FIELDS, check_fields, need, shared_note_dict

ROOT = Path(__file__).resolve().parents[1]
ROUTES = (ROOT / "routes/note/note_routes.py").read_text(encoding="utf-8")
TOOL = (ROOT / "src/tools/notes.py").read_text(encoding="utf-8")
CAL = (ROOT / "src/tools/calendar.py").read_text(encoding="utf-8")
WIPE = (ROOT / "routes/admin_wipe/admin_wipe_routes.py").read_text(encoding="utf-8")
SYSTEM = (ROOT / "src/tools/system.py").read_text(encoding="utf-8")
SCHEMAS = (ROOT / "src/tool_schemas.py").read_text(encoding="utf-8")
DESIGN = (ROOT / "src/design_access.py").read_text(encoding="utf-8")
ACCOUNT = (ROOT / "src/account_data.py").read_text(encoding="utf-8")

NOTE = SimpleNamespace(id="n1", owner="ann", title="Trip", content="pack", note_type="note",
                       items=json.dumps([{"text": "passport", "done": True, "agent_status": "done",
                                          "agent_session_id": "s9"}]),
                       color="blue", label="#private", due_date="2026-12-24T09:00", pinned=True,
                       session_id="s1", agent_session_id="s2", image_url="/uploads/x.png",
                       updated_at=None)


def _route(name: str) -> str:
    m = re.search(rf"\n    def {name}\(.*?(?=\n    @router|\n    # ---|\n    # \(`B1453`|\n    return router)",
                  ROUTES, re.S)
    assert m, name
    return m.group(0)


# ── the rules ───────────────────────────────────────────────────────────────

def test_a_viewer_reads_and_an_editor_changes_the_words_only():
    owner, viewer, editor = (NoteAccess(NOTE, r) for r in ("owner", "viewer", "editor"))
    check_fields(owner, {"pinned", "color", "label", "due_date", "archived"})
    check_fields(editor, {"title", "content", "items", "note_type", "base"})
    with pytest.raises(AccessRefused) as e:
        check_fields(viewer, {"content"})
    assert e.value.status == 403 and "shared it with you as a viewer" in e.value.sentence
    with pytest.raises(AccessRefused) as e:
        check_fields(editor, {"content", "pinned", "label"})
    assert e.value.status == 403
    assert "label, pinned are ann's to set" in e.value.sentence
    assert WORD_FIELDS == {"title", "content", "items", "note_type"}


def test_only_the_owner_shares():
    need(NoteAccess(NOTE, "owner"), "owner")
    with pytest.raises(AccessRefused) as e:
        need(NoteAccess(NOTE, "editor"), "owner")
    assert e.value.status == 403 and "Only ann" in e.value.sentence


def test_an_invitee_sees_the_words_and_whose_it_is_not_the_owners_filing():
    d = shared_note_dict(NOTE, "editor", "sh1")
    assert d["items"] == [{"text": "passport", "done": True}], "no agent bookkeeping"
    assert d["shared"] == {"share": "sh1", "owner": "ann", "role": "editor"}
    for kept_back in ("label", "due_date", "pinned", "session_id", "agent_session_id", "image_url", "owner"):
        assert kept_back not in d


# ── the routes and the doors, read ──────────────────────────────────────────

def test_shared_with_me_is_routed_before_a_notes_own_id():
    assert ROUTES.index('@router.get("/shared")') < ROUTES.index('@router.get("/{note_id}")')


def test_reading_and_saving_go_through_the_one_door():
    get = _route("get_note")
    assert "_access(db, user, note_id)" in get and "shared_note_dict(" in get
    update = _route("update_note")
    door, fields = update.index("_access(db, user, note_id)"), update.index("check_fields(access, body.model_fields_set)")
    assert door < fields < update.index("note_base_is_current(") < update.index("note.title = body.title")
    assert 'raise HTTPException(409, {"error": "note_changed", "note": _as_seen()})' in update
    assert "return _as_seen()" in update, "an invitee is answered with the invitee's copy"


def test_deleting_and_sharing_are_the_owners():
    delete = _route("delete_note")
    assert '_need(_access(db, user, note_id), "owner")' in delete
    assert delete.index("drop_note_shares(db, note.id)") < delete.index("db.delete(note)")
    assert '_need(_access(db, _owner(request), note_id), "owner")' in _route("list_note_shares")
    assert "share_note(db, user, access, body.invitee, body.role)" in _route("add_note_share")
    assert "unshare_note(db, access, share_id)" in _route("remove_note_share")


def test_every_delete_of_a_note_takes_its_shares():
    assert re.search(r"drop_note_shares\(db, note\.id\).*\n\s*db\.delete\(note\)", TOOL)
    assert re.search(r"drop_note_shares\(db, note\.id\)\n\s*db\.delete\(note\)", CAL)
    assert 'db.query(DesignShare).filter(DesignShare.kind == "note").delete(' in WIPE


def test_the_assistant_cannot_share_a_note():
    enum = re.search(r'"name": "manage_notes".*?"enum": \[([^\]]*)\]', SCHEMAS, re.S).group(1)
    assert "share" not in enum
    assert "DesignShare" not in TOOL and "share_note" not in TOOL
    for method in ("POST", "DELETE"):
        assert f'("{method}", "/api/notes"),' in re.sub(r" +", " ", SYSTEM), \
            f"app_api refuses every {method} under /api/notes, the share routes included"


def test_the_studio_lists_and_takes_back_only_its_own_kinds():
    shared_with = DESIGN[DESIGN.index("def shared_with("):DESIGN.index("def public_share(")]
    assert "DesignShare.kind.in_(KINDS)" in shared_with
    revoke = DESIGN[DESIGN.index("def revoke("):DESIGN.index("def shared_with(")]
    assert "DesignShare.kind.in_(KINDS)" in revoke


def test_account_export_and_erase_cover_both_sides_of_a_share():
    person = ACCOUNT[ACCOUNT.index("def _person_tables("):ACCOUNT.index("def _match(")]
    assert '"owner" in cols' in person
    assert 'table.name == "design_shares" and "invitee" in cols' in person


# ── the store, driven ───────────────────────────────────────────────────────

def _world(monkeypatch):
    pytest.importorskip("sqlalchemy")
    from src.agents import evals as E
    import src.note_access as NA
    monkeypatch.setattr(NA, "account_exists", lambda name: name in {"ann", "bo", "cy"})
    return E, NA


def test_a_share_opens_the_note_to_its_invitee_only(monkeypatch):
    E, NA = _world(monkeypatch)
    from core.database import Note
    from src.design_access import shared_with
    with E.isolated() as (factory, _data):
        db = factory()
        nid = str(uuid.uuid4())
        db.add(Note(id=nid, owner="ann", title="Trip", content="pack"))
        db.commit()
        mine = NA.note_access(db, "ann", nid)
        with pytest.raises(AccessRefused) as e:
            NA.note_access(db, "bo", nid)
        assert e.value.status == 404, "not shared: not found"
        with pytest.raises(AccessRefused):
            NA.share_note(db, "ann", mine, "nobody", "viewer")
        with pytest.raises(AccessRefused):
            NA.share_note(db, "ann", mine, "bo", "commenter")
        NA.share_note(db, "ann", mine, "bo", "viewer")
        NA.share_note(db, "ann", mine, "bo", "editor")  # a second share changes the role
        db.commit()
        bo = NA.note_access(db, "bo", nid)
        assert bo.role == "editor" and not bo.mine
        with pytest.raises(AccessRefused):
            NA.note_access(db, "cy", nid)
        with pytest.raises(AccessRefused):
            NA.share_note(db, "bo", bo, "cy", "viewer")
        listed = NA.notes_shared_with(db, "bo")
        assert [n["id"] for n in listed] == [nid] and listed[0]["shared"]["owner"] == "ann"
        assert NA.share_counts(db, "ann") == {nid: 1}
        assert shared_with(db, "bo") == {"designs": [], "systems": []}, "not a design system"
        (only,) = NA.note_shares(db, mine)
        NA.unshare_note(db, mine, only["id"])
        db.commit()
        with pytest.raises(AccessRefused):
            NA.note_access(db, "bo", nid)
        db.close()


def test_deleting_a_note_takes_its_shares(monkeypatch):
    E, NA = _world(monkeypatch)
    from core.database import DesignShare, Note
    with E.isolated() as (factory, _data):
        db = factory()
        nid = str(uuid.uuid4())
        db.add(Note(id=nid, owner="ann", title="Trip"))
        db.commit()
        NA.share_note(db, "ann", NA.note_access(db, "ann", nid), "bo", "viewer")
        db.commit()
        NA.drop_note_shares(db, nid)
        db.commit()
        assert db.query(DesignShare).filter(DesignShare.ref == nid).count() == 0
        db.close()
