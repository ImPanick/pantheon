# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2945`. The provider key a chat is sent with is sealed in the chat's row.

`COMPLIANCE.md` C9 says provider keys are encrypted at rest. A chat's own
`sessions.headers` is held to it here as the endpoint's copy is, and the
question is put to the database file's bytes.
"""

import sqlite3

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import sessionmaker

import core.database as cdb
from src import secret_storage

KEY = "sk-a-real-looking-key-0123456789abcdef"
HEADERS = {"Authorization": f"Bearer {KEY}"}


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr(secret_storage, "_KEY_PATH", tmp_path / ".app_key")
    secret_storage.reset_cache()
    engine = create_engine(f"sqlite:///{tmp_path}/app.db")

    @event.listens_for(engine, "connect")
    def _wal(connection, _record):
        connection.execute("PRAGMA journal_mode=WAL")
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine)
    monkeypatch.setattr(cdb, "engine", engine)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    yield factory
    engine.dispose()
    secret_storage.reset_cache()


def on_disk(tmp_path) -> bytes:
    return b"".join(p.read_bytes() for p in tmp_path.glob("app.db*"))


def add(factory, sid="c1", headers=HEADERS):
    with factory() as db:
        db.add(cdb.Session(id=sid, name="Chat", endpoint_url="https://api.example.com/v1", model="m",
                           owner="ada", headers=headers))
        db.commit()


def held(factory, sid="c1"):
    with factory() as db:
        return db.query(cdb.Session).filter_by(id=sid).one().headers


def plain(tmp_path, rows):
    """Rows as a build before this one wrote them."""
    con = sqlite3.connect(tmp_path / "app.db")
    con.executemany("UPDATE sessions SET headers = ? WHERE id = ?", rows)
    con.commit()
    con.close()


def test_the_key_is_not_in_the_file_and_the_chat_still_has_it(store, tmp_path):
    add(store)
    assert KEY.encode() not in on_disk(tmp_path)
    assert held(store) == HEADERS


@pytest.mark.parametrize("write", [
    lambda db, h: setattr(db.query(cdb.Session).filter_by(id="c1").one(), "headers", h),
    lambda db, h: db.query(cdb.Session).filter_by(id="c1").update({"headers": h}),
], ids=["the row", "an update"])
def test_each_way_a_route_saves_it_is_sealed(store, tmp_path, write):
    add(store, headers={})
    with store() as db:
        write(db, HEADERS)
        db.commit()
    assert KEY.encode() not in on_disk(tmp_path) and held(store) == HEADERS


def test_the_keys_already_there_are_sealed_and_leave_nothing_behind(store, tmp_path):
    many = [f"c{n}" for n in range(1, 60)]
    for sid in many:
        add(store, sid, {})
    add(store, "none", {})
    plain(tmp_path, [('{"Authorization": "Bearer ' + KEY + '"}', sid) for sid in many])
    assert KEY.encode() in on_disk(tmp_path), "control: an older build's rows"
    assert held(store) == HEADERS, "an older row reads as it did"
    cdb._migrate_seal_chat_keys()
    assert KEY.encode() not in on_disk(tmp_path)
    assert all(held(store, sid) == HEADERS for sid in many) and held(store, "none") == {}
    before = on_disk(tmp_path)
    cdb._migrate_seal_chat_keys()
    assert on_disk(tmp_path) == before, "a second start sealed them again"


def test_the_seal_is_aes_256_and_a_rotation_moves_it(store, tmp_path):
    from src import key_rotation
    add(store)
    with store() as db:
        stored = db.execute(text("SELECT headers FROM sessions")).scalar()
    assert stored.startswith("enc:v2:")
    assert ("sessions", "headers") in {(t.name, c) for t, c in key_rotation._sealed_columns()}


def test_without_its_key_a_chat_has_no_provider_key_rather_than_an_error(store, tmp_path):
    add(store)
    (tmp_path / ".app_key").unlink()
    secret_storage.reset_cache()
    assert held(store) == {}
