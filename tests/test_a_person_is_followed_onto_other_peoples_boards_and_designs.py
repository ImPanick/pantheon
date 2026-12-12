# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2550`. A rename, an erase and an export follow a person onto boards and
designs that someone else owns.

Team collaboration plan, phase 0 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). A person reaches someone else's board,
design or note through a share, and leaves their name on its cards,
comments, feed and design notes. None of those columns is called `owner`,
so the rename moved none of them, the erase left assignment behind, and the
export carried none of what they wrote there.

Since `B2554` (phase 3) every share is a grant filed by account id
(`src/access.py`), so a rename leaves it be and the person keeps their place,
and an erase revokes it with the account. What these hold, with the owner's
decision on leavers (2026-12-11: *"Nothing they commented on or contributed
is deleted"*, a deleted account shows as "Former member"):

* a rename moves assignment, authorship, the feed's actor and a design
  note's author to the new name, and every share still reaches them;
* an erase takes every share that reached the person, clears what was
  assigned to them, and keeps every word they wrote on someone else's board
  or design under "Former member";
* a new account with the erased name reaches nothing;
* the export carries what they wrote on other people's boards and designs,
  and what is shared with them, and nobody else's words.
"""
import json
import zipfile
from types import SimpleNamespace

import pytest

from tests.helpers.signed_in import PASSWORD, signed_in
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
    manager = signed_in(monkeypatch, tmp_path / "auth", admin="olivia", members=("bob", "carol", "bobby"))
    yield SimpleNamespace(SessionLocal=SessionLocal, manager=manager, shares={})
    engine.dispose()


def _seed(db):
    """Olivia's board, shared with Bob (editor), Carol (viewer) and Bobby
    (viewer); Bob made, holds and commented on a card; Olivia's design and
    note are shared with Bob, who left a note on the design."""
    from core.database import Board, BoardColumn, Card, CardComment, CardEvent, DesignNote
    from src import access
    am = db.manager
    olivia = am.account_id("olivia")
    s = db.SessionLocal()
    s.add(Board(id="b1", owner="olivia", owner_id=olivia, key="OPS", name="Ops", members="[]"))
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
    for name, role in (("bob", "editor"), ("carol", "viewer"), ("bobby", "viewer")):
        access.give(s, kind="board", ref="b1", owner_id=olivia, principal_id=am.account_id(name),
                    role=role, by="olivia", label="Ops")
    db.shares["design"] = access.give(s, kind="design", ref="home", scope="p", owner_id=olivia,
                                      principal_id=am.account_id("bob"), role="commenter",
                                      by="olivia", label="Home").id
    db.shares["note"] = access.give(s, kind="note", ref="n1", owner_id=olivia,
                                    principal_id=am.account_id("bob"), role="editor",
                                    by="olivia", label="Trip").id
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


def _on_board(db, fn, *args):
    """A board's access is read in a session, as the routes read it."""
    from core.database import Board
    s = db.SessionLocal()
    try:
        return fn(s.get(Board, "b1"), *args)
    finally:
        s.close()


def _design(db, user):
    from src.design_access import design_access
    s = db.SessionLocal()
    try:
        return design_access(s, user, share=db.shares["design"])
    finally:
        s.close()


def _erase(db, name):
    """What deleting an account does: the account goes, then its rows, then
    its shares (`routes/auth_routes.py::_erase_deleted`)."""
    from src.access import forget_account
    from src.account_data import erase_owner
    account_id = db.manager.account_id(name)
    assert db.manager.delete_user(name, "olivia")
    result = erase_owner(SimpleNamespace(), [name])
    forget_account(account_id)
    return result


# ── rename ───────────────────────────────────────────────────────────────────

def test_a_rename_moves_assignment_authorship_and_keeps_every_share(db):
    from core.database import Card, CardComment, CardEvent, DesignNote
    from routes.auth_routes import move_owner_rows
    from src.boards.service import role_of
    _seed(db)
    assert db.manager.rename_user("bob", "robert", "olivia")
    move_owner_rows("bob", "robert")

    assert _on_board(db, role_of, "robert") == "editor"
    assert _on_board(db, role_of, "bob") is None
    assert _on_board(db, role_of, "carol") == "viewer"
    assert _design(db, "robert").role == "commenter"
    card = _row(db, Card, "k1")
    assert (card.assignee, card.created_by) == ("robert", "robert")
    assert _row(db, Card, "k2").assignee == "carol"
    assert _row(db, CardComment, "cm1").author == "robert"
    assert _row(db, CardComment, "cm2").author == "carol"
    assert _row(db, CardEvent, "e1").actor == "robert"
    assert _row(db, DesignNote, "dn1").author == "robert"
    assert _row(db, DesignNote, "dn2").author == "olivia"


def test_a_rename_leaves_a_member_whose_name_only_contains_the_old_one(db):
    """A share names an account by id, so `bobby` is never touched by `bob`'s rename."""
    from routes.auth_routes import move_owner_rows
    from src.boards.service import members_of
    _seed(db)
    assert db.manager.rename_user("bob", "robert", "olivia")
    move_owner_rows("bob", "robert")
    assert _on_board(db, members_of) == [{"name": "robert", "role": "editor"},
                                         {"name": "carol", "role": "viewer"},
                                         {"name": "bobby", "role": "viewer"}]


# ── erase ────────────────────────────────────────────────────────────────────

def test_an_erase_takes_away_access_and_keeps_every_word_as_a_former_members(db):
    from core.database import Card, CardComment, CardEvent, DesignNote, Grant
    from src.account_data import FORMER_MEMBER
    from src.boards.service import members_of, role_of
    _seed(db)
    bob = db.manager.account_id("bob")
    result = _erase(db, "bob")

    assert _on_board(db, members_of) == [{"name": "carol", "role": "viewer"},
                                         {"name": "bobby", "role": "viewer"}]
    assert _on_board(db, role_of, "bob") is None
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
    s = db.SessionLocal()
    try:
        assert s.query(Grant).filter(Grant.principal_id == bob).count() == 0
    finally:
        s.close()
    assert result["left"] == []


def test_a_new_account_with_an_erased_name_reaches_nothing(db):
    from src.account_data import name_has_data
    from src.boards.service import role_of
    from src.design_access import AccessRefused
    _seed(db)
    _erase(db, "bob")
    assert name_has_data("bob") == []
    assert db.manager.create_user("bob", PASSWORD)
    assert _on_board(db, role_of, "bob") is None
    with pytest.raises(AccessRefused):
        _design(db, "bob")


def test_a_name_still_on_someone_elses_board_is_held(db):
    """Until the erase runs, the name is on Olivia's board, so nobody else may
    take it."""
    from src.account_data import name_has_data
    _seed(db)
    held = name_has_data("bob")
    assert "board_card_comments" in held and "board_cards" in held


def test_the_owner_erased_takes_their_own_board_and_nothing_of_anyone_elses(db):
    from core.database import Board, Card, CardComment, DesignNote, Grant
    _seed(db)
    olivia = db.manager.account_id("olivia")
    from src.access import forget_account
    from src.account_data import erase_owner
    erase_owner(SimpleNamespace(), ["olivia"])
    forget_account(olivia)
    assert _row(db, Board, "b1") is None
    assert _row(db, Card, "k1") is None and _row(db, CardComment, "cm1") is None
    assert _row(db, DesignNote, "dn1") is None
    s = db.SessionLocal()
    try:
        assert s.query(Grant).filter(Grant.owner_id == olivia).count() == 0, "her shares go with her things"
    finally:
        s.close()


# ── export ───────────────────────────────────────────────────────────────────

def test_the_export_carries_what_they_wrote_on_other_peoples_work(db, tmp_path):
    from src.account_data import export_owner
    _seed(db)
    out = export_owner(SimpleNamespace(), "bob", auth_manager=db.manager)
    try:
        with zipfile.ZipFile(out["path"]) as zf:
            names = set(zf.namelist())
            comments = json.loads(zf.read("database/board_card_comments-author.json"))
            cards = json.loads(zf.read("database/board_cards-created_by.json"))
            notes = json.loads(zf.read("database/design_notes-author.json"))
            shares = json.loads(zf.read("database/grants.json"))
    finally:
        import os
        os.remove(out["path"])
    assert [c["body"] for c in comments] == ["I'll take this"]
    assert [c["title"] for c in cards] == ["Bob's card"]
    assert [n["text"] for n in notes] == ["The header is too tall"]
    assert shares["given"] == []
    assert sorted((g["kind"], g["item"], g["role"], g["from"]) for g in shares["received"]) == [
        ("board", "Ops", "editor", "olivia"), ("design", "Home", "commenter", "olivia"),
        ("note", "Trip", "editor", "olivia")]
    assert "database/board_card_events-actor.json" not in names
    assert "database/board_cards-assignee.json" not in names
