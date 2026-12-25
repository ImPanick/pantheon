# SPDX-License-Identifier: AGPL-3.0-or-later
"""An event moved twice in quick succession ends where it was put last.

Each edit of an event in a CalDAV calendar is pushed to the server. Pushes of
one event go one after another, each with the event as it is then, so the
server is never left with an earlier edit for the next pull to bring back. An
edit made while a push is on its way stays marked as not pushed.
"""
import asyncio
import threading
from datetime import datetime

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

import core.database as cdb
from src import caldav_sync, caldav_writeback


@pytest.fixture
def calendar(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}", poolclass=NullPool,
                           connect_args={"check_same_thread": False})
    cdb.Base.metadata.create_all(engine)
    monkeypatch.setattr(cdb, "SessionLocal",
                        sessionmaker(bind=engine, autoflush=False, autocommit=False))
    monkeypatch.setattr(caldav_writeback, "_writeback_account",
                        lambda owner, cal: ("https://dav.example/", "u", "p", "acc"))
    with cdb.SessionLocal() as db:
        db.add(cdb.CalendarCal(id="cal", owner="alice", name="Home", source="caldav"))
        db.add(cdb.CalendarEvent(uid="ev", calendar_id="cal", summary="Dentist", description="",
                                 location="", dtstart=datetime(2026, 6, 5, 9),
                                 dtend=datetime(2026, 6, 5, 10), rrule="", origin="caldav"))
        db.commit()

    def move(hour):
        with cdb.SessionLocal() as db:
            ev = db.get(cdb.CalendarEvent, "ev")
            ev.dtstart, ev.dtend = datetime(2026, 6, 5, hour), datetime(2026, 6, 5, hour + 1)
            ev.caldav_sync_pending = "update"
            db.commit()

    def pending():
        with cdb.SessionLocal() as db:
            return db.get(cdb.CalendarEvent, "ev").caldav_sync_pending
    return move, pending


async def test_the_server_keeps_the_last_of_two_quick_edits(calendar, monkeypatch):
    move, pending = calendar
    server, sent, first_is_out, second_landed = {}, [], threading.Event(), threading.Event()

    def push(cal_id, ev, *_):
        sent.append(ev["dtstart"].hour)
        if len(sent) == 1:
            first_is_out.set()
            second_landed.wait(0.5)               # a slow answer to the first
        server["hour"] = ev["dtstart"].hour
        if len(sent) == 2:
            second_landed.set()
        return {"ok": True, "updated": True}
    monkeypatch.setattr(caldav_writeback, "_writeback_blocking", push)

    move(11)
    first = asyncio.create_task(caldav_sync.push_event_update("alice", "ev"))
    await asyncio.to_thread(first_is_out.wait, 5)
    move(15)
    second = asyncio.create_task(caldav_sync.push_event_update("alice", "ev"))
    assert (await first)["ok"] and (await second)["ok"]

    assert server["hour"] == 15, "the server was left with the earlier edit"
    assert pending() is None
    assert caldav_sync._pushing == {}


async def test_an_edit_made_during_a_push_is_still_to_be_pushed(calendar, monkeypatch):
    move, pending = calendar

    def push(cal_id, ev, *_):
        move(15)
        return {"ok": True, "updated": True}
    monkeypatch.setattr(caldav_writeback, "_writeback_blocking", push)
    move(11)
    assert (await caldav_sync.push_event_update("alice", "ev"))["ok"]
    assert pending() == "update", "the next pull would bring the earlier time back"
