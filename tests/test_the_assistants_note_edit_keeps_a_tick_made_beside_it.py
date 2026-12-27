# SPDX-License-Identifier: AGPL-3.0-or-later
"""The assistant ticks or rewrites a note while its person ticks another line:
both stay (`src/row_hold.take`). The tool reads the note, then takes it and reads
it again before it writes. Driven through the real tool over a SQLite file."""
import asyncio
import json
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from src.tools import notes as tool

LIST = [{"text": "milk", "done": False}, {"text": "eggs", "done": False}]


@pytest.fixture
def world(monkeypatch, tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path / 'notes.db'}",
                           connect_args={"check_same_thread": False}, poolclass=NullPool)
    cdb.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    with engine.begin() as c:
        c.exec_driver_sql("PRAGMA journal_mode=WAL")
    db = factory()
    db.add(cdb.Note(id="n1", owner="ada", title="Shop", content="Opened.", items=json.dumps(LIST)))
    db.commit()
    db.close()

    def stored():
        db = factory()
        try:
            n = db.get(cdb.Note, "n1")
            return n.content, json.loads(n.items)
        finally:
            db.close()

    return SimpleNamespace(stored=stored, factory=factory)


@pytest.mark.parametrize("change,after", [
    ({"action": "toggle_item", "index": 0}, ("Opened.", [True, True])),
    ({"action": "update", "content": "Rewritten."}, ("Rewritten.", [False, True])),
])
def test_an_item_ticked_while_the_assistant_works_stays_ticked(world, change, after):
    ticked = [LIST[0], {"text": "eggs", "done": True}]
    came = []

    def they_tick_first(note, _context):
        if came:
            return
        came.append(note.id)
        db = world.factory()
        db.query(cdb.Note).filter(cdb.Note.id == "n1").update({"items": json.dumps(ticked)})
        db.commit()
        db.close()

    event.listen(cdb.Note, "load", they_tick_first)
    try:
        out = asyncio.run(tool.do_manage_notes(json.dumps({"id": "n1", **change}), owner="ada"))
    finally:
        event.remove(cdb.Note, "load", they_tick_first)
    assert came and not out.get("error"), out
    content, items = world.stored()
    assert (content, [i["done"] for i in items]) == after
