# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2550`. A rename, an erase and an export follow a person onto boards and
designs that someone else owns.

Team collaboration plan, phase 0 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). A person reaches someone else's board
through its member list and leaves their name on its cards, comments and
feed; they reach a design or a note through a share, and leave notes on it.
None of those columns is called `owner`, so the rename moved none of them
(the member list and the shares stayed under the old name, so the renamed
person lost the board, and a new account taking the old name walked onto
it), the erase left membership and assignment behind, and the export
carried none of what they wrote there.

What these hold, with the owner's decision on leavers (2026-12-11: *"Nothing
they commented on or contributed is deleted"*, a deleted account shows as
"Former member"):

* a rename moves membership, assignment, authorship, the feed's actor, a
  share's invitee and a design note's author to the new name;
* an erase removes the person from every member list and share, clears what
  was assigned to them, and keeps every word they wrote on someone else's
  board or design under "Former member";
* a new account with the erased name reaches nothing;
* the export carries what they wrote on other people's boards and designs,
  and the boards they belong to, and nobody else's words.
"""
import json
import zipfile
from types import SimpleNamespace

import pytest

from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def db(monkeypatch, tmp_path):
    import core.database as cdb
    import src.constants as constants
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    monkeypatch.setattr(constants, "MEMORY_FILE", str(tmp_path / "memory.json"))
    monkeypatch.setattr(constants, "DEEP_RESEARCH_DIR", str(tmp_path / "deep_research"))
    monkeypatch.setattr(constants, "SKILLS_DIR", str(tmp_path / "skills"))
    import routes.personal_routes as pr
    monkeypatch.setattr(pr, "UPLOADS_DIR", str(tmp_path / "personal_uploads"))
    prefs = {"_users": {}}
    import routes.prefs_routes as prefs_routes
    monkeypatch.setattr(prefs_routes, "_load", lambda: prefs)
    monkeypatch.setattr(prefs_routes, "_save", lambda p: prefs.update(p))
    import src.workstation_client as wc
    monkeypatch.setattr(wc, "enabled", lambda: False)
    yield SimpleNamespace(SessionLocal=SessionLocal)
    engine.dispose()


def _seed(db):
    """Olivia's board, shared with Bob (editor) and Carol (viewer); Bob made,
    holds and commented on a card; Olivia's design and note are shared with
    Bob, who left a note on the design."""
    from core.database import (Board, BoardColumn, Card, CardComment, CardEvent,
                               DesignNote, DesignShare)
    s = db.SessionLocal()
    s.add(Board(id="b1", owner="olivia", key="OPS", name="Ops",
                members=json.dumps([{"name": "bob", "role": "editor"},
                                    {"name": "carol", "role": "viewer"}])))
    s.add(BoardColumn(id="c1", board_id="b1", owner="olivia", name="Inbox", kind="inbox"))
    s.add(Card(id="k1", board_id="b1", owner="olivia", number=1, title="Bob's card",
               column_id="c1", assignee="bob", created_by="bob"))
    s.add(Card(id="k2", board_id="b1", owner="olivia", number=2, title="Olivia's card",
               column_id="c1", assignee="carol", created_by="olivia"))
    s.add(CardComment(id="cm1", board_id="b1", owner="olivia", card_id="k1", author="bob",
                      body="I'll take this"))
    s.add(CardComment(id="cm2", board_id="b1", owner="olivia", card_id="k1", author="carol",
                      body="Thanks Bob"))
    s.add(CardEvent(id="e1", board_id="b1", owner="olivia", card_id="k1", seq=1,
                    kind="card_claimed", actor="bob"))
    s.add(DesignShare(id="sh1", kind="design", owner="olivia", project="p", ref="home",
                      invitee="bob", role="commenter"))
    s.add(DesignShare(id="sh2", kind="note", owner="olivia", project="", ref="n1",
                      invitee="bob", role="editor"))
    s.add(DesignNote(id="dn1", kind="design", owner="olivia", project="p", ref="home",
                     author="bob", text="The header is too tall"))
    s.add(DesignNote(id="dn2", kind="design", owner="olivia", project="p", ref="home",
                     author="olivia", text="Agreed"))
    s.commit()
    s.close()


def _row(db, model, key):
    s = db.SessionLocal()
    try:
        row = s.get(model, key)
        s.expunge(row) if row is not None else None
        return row
    finally:
        s.close()


def _board(db):
    from core.database import Board
    return _row(db, Board, "b1")


# ── rename ───────────────────────────────────────────────────────────────────

def test_a_rename_moves_membership_assignment_authorship_and_shares(db):
    from core.database import Card, CardComment, CardEvent, DesignNote, DesignShare
    from routes.auth_routes import move_owner_rows
    from src.boards.service import role_of
    _seed(db)
    move_owner_rows("bob", "robert")

    board = _board(db)
    assert role_of(board, "robert") == "editor"
    assert role_of(board, "bob") is None
    assert role_of(board, "carol") == "viewer"
    card = _row(db, Card, "k1")
    assert (card.assignee, card.created_by) == ("robert", "robert")
    assert _row(db, Card, "k2").assignee == "carol"
    assert _row(db, CardComment, "cm1").author == "robert"
    assert _row(db, CardComment, "cm2").author == "carol"
    assert _row(db, CardEvent, "e1").actor == "robert"
    assert _row(db, DesignShare, "sh1").invitee == "robert"
    assert _row(db, DesignShare, "sh2").invitee == "robert"
    assert _row(db, DesignNote, "dn1").author == "robert"
    assert _row(db, DesignNote, "dn2").author == "olivia"


def test_a_rename_leaves_a_member_whose_name_only_contains_the_old_one(db):
    """The member list is JSON; a substring match would rename `bobby` too."""
    from core.database import Board
    from routes.auth_routes import move_owner_rows
    from src.boards.service import members_of
    _seed(db)
    s = db.SessionLocal()
    b = s.get(Board, "b1")
    b.members = json.dumps([{"name": "bob", "role": "editor"}, {"name": "bobby", "role": "viewer"}])
    s.commit()
    s.close()
    move_owner_rows("bob", "robert")
    assert members_of(_board(db)) == [{"name": "robert", "role": "editor"},
                                      {"name": "bobby", "role": "viewer"}]


# ── erase ────────────────────────────────────────────────────────────────────

def test_an_erase_takes_away_access_and_keeps_every_word_as_a_former_members(db):
    from core.database import Card, CardComment, CardEvent, DesignNote, DesignShare
    from src.account_data import FORMER_MEMBER, erase_owner
    from src.boards.service import members_of, role_of
    _seed(db)
    result = erase_owner(SimpleNamespace(), ["bob"])

    board = _board(db)
    assert members_of(board) == [{"name": "carol", "role": "viewer"}]
    assert role_of(board, "bob") is None
    card = _row(db, Card, "k1")
    assert card is not None and card.title == "Bob's card"
    assert card.assignee is None and card.created_by == FORMER_MEMBER
    assert _row(db, Card, "k2").assignee == "carol"
    comment = _row(db, CardComment, "cm1")
    assert (comment.author, comment.body) == (FORMER_MEMBER, "I'll take this")
    assert _row(db, CardComment, "cm2").author == "carol"
    assert _row(db, CardEvent, "e1").actor == FORMER_MEMBER
    note = _row(db, DesignNote, "dn1")
    assert (note.author, note.text) == (FORMER_MEMBER, "The header is too tall")
    assert _row(db, DesignShare, "sh1") is None and _row(db, DesignShare, "sh2") is None
    assert result["left"] == []


def test_a_new_account_with_an_erased_name_reaches_nothing(db):
    from src.account_data import erase_owner, name_has_data
    from src.boards.service import role_of
    from src.design_access import AccessRefused, design_access
    _seed(db)
    erase_owner(SimpleNamespace(), ["bob"])
    assert name_has_data("bob") == []
    assert role_of(_board(db), "bob") is None
    s = db.SessionLocal()
    try:
        with pytest.raises(AccessRefused):
            design_access(s, "bob", share="sh1")
    finally:
        s.close()


def test_a_name_still_on_someone_elses_board_is_held(db):
    """Until the erase runs, the name is on Olivia's board, so nobody else may
    take it."""
    from src.account_data import name_has_data
    _seed(db)
    held = name_has_data("bob")
    assert "boards" in held and "board_card_comments" in held


def test_the_owner_erased_takes_their_own_board_and_nothing_of_anyone_elses(db):
    from core.database import Board, Card, CardComment, DesignNote
    from src.account_data import erase_owner
    _seed(db)
    erase_owner(SimpleNamespace(), ["olivia"])
    assert _row(db, Board, "b1") is None
    assert _row(db, Card, "k1") is None and _row(db, CardComment, "cm1") is None
    assert _row(db, DesignNote, "dn1") is None


# ── export ───────────────────────────────────────────────────────────────────

def test_the_export_carries_what_they_wrote_on_other_peoples_work(db, tmp_path):
    from src.account_data import export_owner
    _seed(db)
    am = SimpleNamespace(users={"bob": {"id": "x"}})
    out = export_owner(SimpleNamespace(), "bob", auth_manager=am)
    try:
        with zipfile.ZipFile(out["path"]) as zf:
            names = set(zf.namelist())
            comments = json.loads(zf.read("database/board_card_comments-author.json"))
            cards = json.loads(zf.read("database/board_cards-created_by.json"))
            notes = json.loads(zf.read("database/design_notes-author.json"))
            boards = json.loads(zf.read("database/boards-members.json"))
    finally:
        import os
        os.remove(out["path"])
    assert [c["body"] for c in comments] == ["I'll take this"]
    assert [c["title"] for c in cards] == ["Bob's card"]
    assert [n["text"] for n in notes] == ["The header is too tall"]
    assert boards == [{"id": "b1", "key": "OPS", "name": "Ops", "owner": "olivia", "role": "editor"}]
    assert "database/board_card_events-actor.json" not in names
    assert "database/board_cards-assignee.json" not in names
