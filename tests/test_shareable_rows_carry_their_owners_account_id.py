# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2551`. Every row that can be shared carries its owner's account id, and
access reads the id first.

Team collaboration plan, phase 0 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). A username can change, be erased and, once
nothing is left under it, be taken by a new account; sharing between people
needs a key that never moves. What these hold:

* an existing SQLite database gets `owner_id` (and `invitee_id` on shares)
  at start, after a byte-for-byte copy of the file is retired, and a second
  start changes nothing;
* the backfill gives a row the id of the account its name is, leaves a row
  whose name is no account (or not exactly one) empty, and fills nothing twice;
* the rollback empties every id, and names decide again;
* a new row is stamped as it is written;
* a row with an id belongs to that account, whatever its name says, so a new
  account with an erased person's name opens nothing of theirs; a row with no
  id yet is still found by name.
"""
import os
import uuid
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, inspect, text

ALICE = str(uuid.uuid4())
OLD_ALICE = str(uuid.uuid4())
BOB = str(uuid.uuid4())


class _Accounts:
    """The two methods of `core.auth.AuthManager` the ids are read through."""

    def __init__(self, users):
        self.users = users

    def account_id(self, username):
        row = self.users.get((username or "").strip().lower())
        return row.get("id") if isinstance(row, dict) else None


@pytest.fixture
def accounts(monkeypatch):
    import core.auth as auth
    manager = _Accounts({"alice": {"id": ALICE}, "bob": {"id": BOB}})
    monkeypatch.setattr(auth, "_SHARED_AUTH_MANAGER", manager)
    return manager


@pytest.fixture
def old_db(tmp_path):
    """A database made before this phase: today's tables without the ids."""
    import core.database as cdb
    from src.owner_ids import ID_COLUMNS
    path = tmp_path / "data" / "pantheon.db"
    path.parent.mkdir()
    engine = create_engine(f"sqlite:///{path}")
    cdb.Base.metadata.create_all(engine)
    with engine.begin() as c:
        for table, _name, column in ID_COLUMNS:
            c.execute(text(f"DROP INDEX IF EXISTS ix_{table}_{column}"))
            c.execute(text(f"ALTER TABLE {table} DROP COLUMN {column}"))
        stamp = datetime(2026, 1, 2, 3, 4, 5)
        for sid, owner in (("s1", "alice"), ("s2", "bob"), ("s3", "ghost"),
                           ("s4", "Alice"), ("s5", None)):
            c.execute(cdb.Session.__table__.insert().values(
                id=sid, owner=owner, name="t", endpoint_url="e", model="m",
                created_at=stamp, updated_at=stamp, last_accessed=stamp))
        c.execute(cdb.DesignShare.__table__.insert().values(
            id="d1", kind="design", owner="alice", project="", ref="x", invitee="bob",
            role="viewer"))
    yield SimpleNamespace(engine=engine, path=str(path))
    engine.dispose()


def _ids(engine, table, column="owner_id"):
    with engine.connect() as c:
        return dict(c.execute(text(f"SELECT id, {column} FROM {table} ORDER BY id")).all())


def test_an_old_database_gets_the_columns_after_its_file_is_retired(old_db):
    from core.database import _migrate_add_owner_ids
    before = open(old_db.path, "rb").read()
    added = _migrate_add_owner_ids(old_db.engine)
    assert ("sessions", "owner_id") in added and ("design_shares", "invitee_id") in added
    cols = {c["name"] for c in inspect(old_db.engine).get_columns("design_shares")}
    assert {"owner_id", "invitee_id"} <= cols
    retired = os.path.join(os.path.dirname(old_db.path), "retired")
    folders = os.listdir(retired)
    assert len(folders) == 1 and folders[0].endswith("pre-owner-ids")
    assert open(os.path.join(retired, folders[0], "pantheon.db"), "rb").read() == before
    # A second start finds the columns and neither changes nor copies anything.
    assert _migrate_add_owner_ids(old_db.engine) == []
    assert len(os.listdir(retired)) == 1


def test_no_retired_copy_means_no_id_is_written(old_db, monkeypatch, accounts):
    """The code reads the columns, so they are added empty either way; the
    copy guards the backfill, which then fills nothing that start."""
    import src.owner_ids as oi
    import src.retired_stores as rs
    from core.database import _migrate_add_owner_ids

    def refuse(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(rs, "retire", refuse)
    monkeypatch.setattr(oi, "BACKFILL_HELD", None)
    assert ("sessions", "owner_id") in _migrate_add_owner_ids(old_db.engine)
    assert "owner_id" in {c["name"] for c in inspect(old_db.engine).get_columns("sessions")}
    assert oi.BACKFILL_HELD == "disk full"
    calls = []
    monkeypatch.setattr(oi, "backfill", lambda *a, **k: calls.append(1))
    oi.backfill_at_start(accounts)
    assert calls == [], "no copy, no ids written"
    assert set(_ids(old_db.engine, "sessions").values()) == {None}


def test_the_backfill_gives_each_row_its_accounts_id_and_nothing_else(old_db, accounts):
    from core.database import _migrate_add_owner_ids
    from src.owner_ids import backfill
    _migrate_add_owner_ids(old_db.engine)
    filled = backfill(old_db.engine, accounts)
    assert filled == {"sessions.owner_id": 2, "design_shares.owner_id": 1,
                      "design_shares.invitee_id": 1}
    # "ghost" is no account, "Alice" is not exactly one, a NULL owner is nobody's.
    assert _ids(old_db.engine, "sessions") == {"s1": ALICE, "s2": BOB, "s3": None,
                                                "s4": None, "s5": None}
    assert _ids(old_db.engine, "design_shares", "invitee_id") == {"d1": BOB}
    assert backfill(old_db.engine, accounts) == {}
    # Filing a chat under an id is not an edit: it keeps its place in the list.
    with old_db.engine.connect() as c:
        assert {str(v)[:19] for v in c.execute(text(
            "SELECT updated_at FROM sessions UNION SELECT last_accessed FROM sessions")).scalars()} == {
            "2026-01-02 03:04:05"}


def test_the_rollback_empties_every_id(old_db, accounts):
    from core.database import _migrate_add_owner_ids
    from src.owner_ids import backfill, clear
    _migrate_add_owner_ids(old_db.engine)
    backfill(old_db.engine, accounts)
    assert clear(old_db.engine) == {"sessions.owner_id": 2, "design_shares.owner_id": 1,
                                    "design_shares.invitee_id": 1}
    assert set(_ids(old_db.engine, "sessions").values()) == {None}
    assert set(_ids(old_db.engine, "design_shares", "invitee_id").values()) == {None}


@pytest.fixture
def db():
    import core.database as cdb
    from tests.helpers.sqlite_db import make_temp_sqlite
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    yield SessionLocal
    engine.dispose()


def test_a_new_row_is_stamped_as_it_is_written(db, accounts):
    from core.database import DesignShare, Session
    s = db()
    s.add(Session(id="n1", name="t", endpoint_url="e", model="m", owner="alice"))
    s.add(Session(id="n2", name="t", endpoint_url="e", model="m", owner="ghost"))
    s.add(DesignShare(id="sh", kind="design", owner="alice", project="", ref="x",
                      invitee="bob", role="viewer"))
    s.commit()
    assert s.get(Session, "n1").owner_id == ALICE
    assert s.get(Session, "n2").owner_id is None
    share = s.get(DesignShare, "sh")
    assert (share.owner_id, share.invitee_id) == (ALICE, BOB)
    s.close()


def test_a_new_account_with_an_erased_persons_name_opens_nothing_of_theirs(db, accounts):
    """The old Alice's chat still carries her id; the Alice of today has
    another, so neither the check nor the list gives it to her."""
    from core.database import DesignShare, Session
    from src.design_access import AccessRefused, design_access
    from src.owner_ids import owned, owns
    s = db()
    s.add(Session(id="old", name="t", endpoint_url="e", model="m", owner="alice", owner_id=OLD_ALICE))
    s.add(Session(id="new", name="t", endpoint_url="e", model="m", owner="alice"))
    s.add(Session(id="legacy", name="t", endpoint_url="e", model="m", owner="alice"))
    s.add(DesignShare(id="sh", kind="design", owner="bob", project="", ref="x",
                      invitee="alice", invitee_id=OLD_ALICE, role="editor"))
    s.commit()
    s.query(Session).filter(Session.id == "legacy").update({"owner_id": None})
    s.commit()
    assert not owns(s.get(Session, "old"), "alice")
    assert owns(s.get(Session, "new"), "alice")
    assert owns(s.get(Session, "legacy"), "alice")  # no id yet: by name, as before
    mine = {r.id for r in s.query(Session).filter(owned(Session, "alice")).all()}
    assert mine == {"new", "legacy"}
    with pytest.raises(AccessRefused):
        design_access(s, "alice", share="sh")
    s.close()


def test_a_renamed_person_keeps_what_carries_their_id(db, accounts):
    """A rename moves the name; the id never moves, so both agree."""
    from core.database import Session
    from src.owner_ids import owns
    s = db()
    s.add(Session(id="c1", name="t", endpoint_url="e", model="m", owner="alice"))
    s.commit()
    row = s.get(Session, "c1")
    accounts.users = {"alicia": {"id": ALICE}, "bob": {"id": BOB}}
    row.owner = "alicia"
    s.commit()
    assert owns(row, "alicia") and not owns(row, "alice")
    s.close()


def test_without_accounts_names_decide_as_before(db, monkeypatch):
    import core.auth as auth
    from core.database import Session
    from src.owner_ids import owned, owns
    monkeypatch.setattr(auth, "_SHARED_AUTH_MANAGER", None)
    s = db()
    s.add(Session(id="c1", name="t", endpoint_url="e", model="m", owner="alice", owner_id=OLD_ALICE))
    s.commit()
    assert owns(s.get(Session, "c1"), "alice")
    assert [r.id for r in s.query(Session).filter(owned(Session, "alice")).all()] == ["c1"]
    s.close()
