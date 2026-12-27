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


def _ics(uid, hour, title):
    return (f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:{uid}\r\nSUMMARY:{title}\r\n"
            f"DTSTART:{_DAY:%Y%m%d}T{hour:02d}0000\r\nDTEND:{_DAY:%Y%m%d}T{hour + 1:02d}0000\r\n"
            "END:VEVENT\r\nEND:VCALENDAR\r\n")


_DAY = datetime.now()


def test_an_edit_made_while_a_pull_is_read_is_not_written_over(calendar, monkeypatch):
    """A pull reads a whole year of events before it writes them. An event
    edited in that time keeps the edit, and it is pushed as it was edited."""
    move, pending = calendar
    url = "https://dav.example/alice/home/"
    cal_id = caldav_sync._stable_cal_id(url, owner="alice", account_id="acc")
    with cdb.SessionLocal() as db:
        db.add(cdb.CalendarCal(id=cal_id, owner="alice", name="Home", source="caldav"))
        db.get(cdb.CalendarEvent, "ev").calendar_id = cal_id
        db.commit()

    class _Event:
        def __init__(self, uid, hour, title, then=None):
            self.url, self._ics, self._then = url + uid, _ics(uid, hour, title), then

        @property
        def data(self):
            if self._then:
                self._then()
            return self._ics

    class _Remote:
        name = "Home"

        def __init__(self):
            self.url = url

        def date_search(self, **_):
            return [_Event("ev", 9, "Dentist (moved)"), _Event("other", 12, "Lunch", lambda: move(15))]

    class _Client:
        def principal(self):
            return self

        def calendars(self):
            return [_Remote()]

        def close(self):
            pass
    monkeypatch.setattr(caldav_sync, "_build_dav_client", lambda *a: _Client())
    out = caldav_sync._sync_blocking("alice", url, "u", "p", "acc")
    assert out["errors"] == [] and out["events"] == 2

    with cdb.SessionLocal() as db:
        ev = db.get(cdb.CalendarEvent, "ev")
        assert (ev.dtstart.hour, ev.summary) == (15, "Dentist"), "the pull wrote over the edit"
        assert db.get(cdb.CalendarEvent, "other").summary == "Lunch"
    assert pending() == "update"

    monkeypatch.setattr(_Remote, "date_search",
                        lambda self, **_: [_Event("other", 12, "Lunch with Sam"), _Event("ev", 9, "x")])
    caldav_sync._sync_blocking("alice", url, "u", "p", "acc")
    with cdb.SessionLocal() as db:
        assert db.get(cdb.CalendarEvent, "other").summary == "Lunch with Sam", "a pull still updates"
        assert db.get(cdb.CalendarEvent, "ev").dtstart.hour == 15
