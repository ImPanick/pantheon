# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2943`. An edit to a synced event is made in the server's own copy of it.

The copy was replaced by one built from the ten things Pantheon keeps, so
everything else in it went: guests, organizer, alarms, time zone, occurrences
that had been moved. And the pull read a moved occurrence as the series itself.

Every test here drives the pull and the push the app uses, against a calendar
server kept in memory that answers as the `caldav` library does: a copy with
its etag, `load`, and a `save` that refuses a stale one.
"""

import json
import re
from datetime import datetime, timedelta

import pytest
from caldav.lib.error import ETagMismatchError, NotFoundError
from icalendar import Calendar

import core.database as db
from src import caldav_sync, caldav_writeback

URL = "https://dav.example.com/c/"
CAL_ID = caldav_sync._stable_cal_id(URL, owner="ada", account_id="acc")

DAY = (datetime.now() + timedelta(days=9)).replace(hour=0, minute=0, second=0, microsecond=0)


def at(day: int, hour: int, minute: int = 0) -> str:
    return (DAY + timedelta(days=day, hours=hour, minutes=minute)).strftime("%Y%m%dT%H%M%S")


SERIES = f"""BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Another app//EN
X-WR-CALNAME:Work
BEGIN:VTIMEZONE
TZID:Kathmandu office
BEGIN:STANDARD
DTSTART:19700101T000000
TZOFFSETFROM:+0545
TZOFFSETTO:+0545
END:STANDARD
END:VTIMEZONE
BEGIN:VEVENT
UID:u1
DTSTAMP:20260101T000000Z
DTSTART;TZID=Kathmandu office:{at(0, 9)}
DTEND;TZID=Kathmandu office:{at(0, 10)}
RRULE:FREQ=WEEKLY;WKST=SU
EXDATE;TZID=Kathmandu office:{at(21, 9)}
SUMMARY;LANGUAGE=en:Weekly sync
DESCRIPTION:Agenda in the shared folder
X-ALT-DESC;FMTTYPE=text/html:<b>Agenda</b> in the shared folder
LOCATION:Room 4
ORGANIZER;CN="Boss, The":mailto:boss@example.com
ATTENDEE;PARTSTAT=ACCEPTED;CN=A person with a long enough name to need two lin
 es:mailto:a@example.com
ATTENDEE;PARTSTAT=TENTATIVE:mailto:b@example.com
URL:https://meet.example.com/abc
CATEGORIES:work
SEQUENCE:4
X-SOMEBODYS-OWN:kept
BEGIN:VALARM
ACTION:DISPLAY
TRIGGER:-PT15M
DESCRIPTION:In a quarter of an hour
SUMMARY:An alarm has one too
END:VALARM
END:VEVENT
BEGIN:VEVENT
UID:u1
DTSTAMP:20260101T000000Z
RECURRENCE-ID;TZID=Kathmandu office:{at(7, 9)}
DTSTART;TZID=Kathmandu office:{at(7, 14)}
DTEND;TZID=Kathmandu office:{at(7, 15)}
SUMMARY:Weekly sync (moved)
ATTENDEE;PARTSTAT=DECLINED:mailto:b@example.com
END:VEVENT
END:VCALENDAR
"""


class Copy:
    """An event on the server, as the `caldav` library hands it over."""

    def __init__(self, server, text):
        self.server, self.data, self.url = server, text, URL + "u1.ics"
        self.etag, self.raw_data = str(server.version), text.encode()

    def load(self):
        self.data, self.etag = self.server.text, str(self.server.version)
        self.raw_data = self.server.text.encode()
        return self

    def save(self, raw_data=None, precondition="auto", **_kw):
        if self.server.meanwhile:
            self.server.put(self.server.meanwhile.pop(0)(self.server.text))
        if self.etag != str(self.server.version):
            raise ETagMismatchError("412")
        self.server.put((raw_data or self.data).decode() if isinstance(raw_data or self.data, bytes) else self.data)

    def delete(self):
        self.server.text = None


class Server:
    url, name = URL, "Work"

    def __init__(self, text):
        self.text, self.version, self.puts, self.meanwhile = text, 1, 0, []
        self.down = False

    def put(self, text):
        self.text, self.version, self.puts = text, self.version + 1, self.puts + 1

    def date_search(self, **_kw):
        return [Copy(self, self.text)] if self.text else []

    def event_by_uid(self, uid):
        if self.down:
            raise OSError("the server did not answer")
        if not self.text or f"UID:{uid}" not in self.text:
            raise NotFoundError(uid)
        return Copy(self, self.text)

    def save_event(self, ical):
        self.put(ical)
        return Copy(self, ical)

    def principal(self):
        return self

    def calendars(self):
        return [self]

    def close(self):
        pass


@pytest.fixture
def synced(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}", connect_args={"check_same_thread": False})
    db.Base.metadata.create_all(engine)
    monkeypatch.setattr(db, "SessionLocal", sessionmaker(bind=engine, autoflush=False))

    def make(text=SERIES):
        server = Server(text)
        monkeypatch.setattr(caldav_sync, "_build_dav_client", lambda *a, **k: server)
        return server
    return make


def pull():
    return caldav_sync._sync_blocking("ada", URL, "u", "p", "acc")


def row():
    session = db.SessionLocal()
    try:
        return session.query(db.CalendarEvent).filter_by(uid="u1").one()
    finally:
        session.close()


def change(**fields):
    """Change the event here and push it, as the calendar's save does."""
    session = db.SessionLocal()
    try:
        event = session.query(db.CalendarEvent).filter_by(uid="u1").one()
        for name, value in fields.items():
            setattr(event, name, value)
        event.caldav_sync_pending = "update"
        session.commit()
        payload = caldav_sync._event_payload(event)
    finally:
        session.close()
    result = caldav_writeback._writeback_blocking(CAL_ID, payload, False, URL, "u", "p", "ada", "acc")
    caldav_writeback._persist_writeback_result("ada", CAL_ID, "u1", result, delete=False, pushed=payload)
    return result


def lines(text) -> list:
    return re.sub(r"\r?\n[ \t]", "", text).splitlines()


def changed_lines(before, after) -> tuple[list, list]:
    """What went and what came, without the two dates that say when it was saved."""
    a, b = lines(before), lines(after)
    quiet = ("DTSTAMP", "LAST-MODIFIED")
    return ([x for x in a if a.count(x) > b.count(x) and not x.startswith(quiet)],
            [x for x in b if b.count(x) > a.count(x) and not x.startswith(quiet)])


# ── What the push writes ──


def test_a_new_title_changes_the_title_and_nothing_else(synced):
    server = synced()
    pull()
    assert change(summary="Weekly, renamed; now with: punctuation")["ok"]
    went, came = changed_lines(SERIES, server.text)
    assert went == ["SUMMARY;LANGUAGE=en:Weekly sync"]
    assert came == ["SUMMARY:Weekly\\, renamed\\; now with: punctuation"]
    assert row().caldav_sync_pending is None


@pytest.mark.parametrize("field, value, gone, there", [
    ("location", "Room 5", ["LOCATION:Room 4"], ["LOCATION:Room 5"]),
    ("location", "", ["LOCATION:Room 4"], []),
    ("description", "See the wiki", ["DESCRIPTION:Agenda in the shared folder",
                                     "X-ALT-DESC;FMTTYPE=text/html:<b>Agenda</b> in the shared folder"],
     ["DESCRIPTION:See the wiki"]),
])
def test_each_word_is_changed_on_its_own(synced, field, value, gone, there):
    server = synced()
    pull()
    assert change(**{field: value})["ok"]
    assert changed_lines(SERIES, server.text) == (gone, there)


def test_a_new_time_is_written_in_the_zone_the_event_was_in(synced):
    server = synced()
    pull()
    start = row().dtstart
    assert change(dtstart=start + timedelta(hours=2), dtend=start + timedelta(hours=3))["ok"]
    went, came = changed_lines(SERIES, server.text)
    zone = "TZID=Kathmandu office"
    assert came == [
        f"DTSTART;{zone}:{at(0, 11)}", f"DTEND;{zone}:{at(0, 12)}",
        # What was skipped and what was moved on its own are named by the
        # series' time, so they are named by the new one.
        f"EXDATE;{zone}:{at(21, 11)}", "SEQUENCE:5", f"RECURRENCE-ID;{zone}:{at(7, 11)}"]
    assert len(went) == 5
    pull()
    assert row().dtstart == start + timedelta(hours=2)
    assert json.loads(row().recurrence_exdates) == [
        (start + timedelta(days=21, hours=2)).strftime("%Y-%m-%dT%H:%M")]


def test_one_more_skipped_occurrence_is_one_more_line(synced):
    server = synced()
    pull()
    key = (row().dtstart + timedelta(days=14)).strftime("%Y-%m-%dT%H:%M")
    assert change(recurrence_exdates=json.dumps([*json.loads(row().recurrence_exdates), key]))["ok"]
    went, came = changed_lines(SERIES, server.text)
    assert went == ["SEQUENCE:4"]
    assert sorted(came) == [f"EXDATE;TZID=Kathmandu office:{at(14, 9)}", "SEQUENCE:5"]


def test_skipping_an_occurrence_that_was_moved_takes_the_moved_one_too(synced):
    server = synced()
    pull()
    key = (row().dtstart + timedelta(days=7)).strftime("%Y-%m-%dT%H:%M")
    assert change(recurrence_exdates=json.dumps([*json.loads(row().recurrence_exdates), key]))["ok"]
    assert "RECURRENCE-ID" not in server.text and "BEGIN:VALARM" in server.text
    assert f"EXDATE;TZID=Kathmandu office:{at(7, 9)}" in lines(server.text)


def test_an_event_that_repeats_no_longer_keeps_its_guests(synced):
    server = synced()
    pull()
    assert change(rrule="")["ok"]
    assert "RRULE" not in server.text and "EXDATE" not in server.text and "RECURRENCE-ID" not in server.text
    assert server.text.count("ATTENDEE") == 2 and "ORGANIZER" in server.text


def test_an_edit_that_changes_nothing_on_the_server_sends_nothing(synced):
    server = synced()
    pull()
    assert change(color="#ff0000")["ok"]
    assert server.puts == 0 and server.text == SERIES
    assert row().caldav_sync_pending is None


def test_line_ends_and_folds_stay_as_they_came(synced):
    text = SERIES.replace("\n", "\r\n")
    server = synced(text)
    pull()
    assert change(summary="Renamed")["ok"]
    assert "\r\nATTENDEE;PARTSTAT=ACCEPTED;CN=A person with a long enough name to need two lin\r\n es:" in server.text
    assert "\n" not in server.text.replace("\r\n", "")
    Calendar.from_ical(server.text)


def test_a_length_given_as_a_duration_is_read_and_kept(synced):
    text = re.sub(r"DTEND;TZID=Kathmandu office:%s" % at(0, 10), "DURATION:PT2H30M", SERIES)
    server = synced(text)
    pull()
    assert row().dtend - row().dtstart == timedelta(hours=2, minutes=30)
    assert change(summary="Renamed")["ok"]
    assert "DURATION:PT2H30M" in lines(server.text)


# ── What somebody else changed ──


def test_what_changed_on_the_server_since_the_last_pull_stays(synced):
    server = synced()
    pull()
    moved = SERIES.replace("LOCATION:Room 4", "LOCATION:Room 9").replace(f":{at(0, 9)}", f":{at(0, 8)}", 1)
    server.put(moved)
    assert change(summary="Renamed")["ok"]
    went, came = changed_lines(moved, server.text)
    assert came == ["SUMMARY:Renamed"] and len(went) == 1
    pull()
    assert (row().summary, row().location) == ("Renamed", "Room 9")


def test_a_copy_that_changed_under_the_edit_is_read_again(synced):
    server = synced()
    pull()
    server.meanwhile.append(lambda text: text.replace("PARTSTAT=TENTATIVE", "PARTSTAT=ACCEPTED"))
    assert change(summary="Renamed")["ok"]
    assert server.text.count("PARTSTAT=ACCEPTED") == 2 and "SUMMARY:Renamed" in server.text


def test_a_copy_that_never_stands_still_is_left_and_tried_later(synced):
    server = synced()
    pull()
    server.meanwhile += [lambda text: text + " "] * 9
    assert not change(summary="Renamed")["ok"]
    assert "Renamed" not in server.text and row().caldav_sync_pending == "update"


# ── When the server's copy can't be edited ──


@pytest.mark.parametrize("text", ["", "not a calendar", SERIES.replace("UID:u1", "UID:other"),
                                  SERIES.replace("DTSTART;TZID=Kathmandu office", "X-START")])
def test_a_copy_that_cant_be_read_is_never_written_over(text):
    event = {"uid": "u1", "summary": "Renamed", "description": "", "location": "",
             "dtstart": DAY, "dtend": DAY + timedelta(hours=1), "all_day": False, "is_utc": True,
             "rrule": "", "recurrence_exdates": []}
    from src.ical_in_place import CannotEdit, edit
    with pytest.raises(CannotEdit):
        edit(text, event)


def test_no_answer_is_not_taken_for_an_event_that_is_gone(synced):
    server = synced()
    pull()
    server.down = True
    assert not change(summary="Renamed")["ok"]
    assert server.text == SERIES and row().caldav_sync_pending == "update"
    gone = caldav_writeback._writeback_blocking(CAL_ID, {"uid": "u1"}, True, URL, "u", "p", "ada", "acc")
    assert not gone["ok"]


# ── What the pull reads ──


def test_a_moved_occurrence_does_not_take_the_place_of_its_series(synced):
    synced()
    pull()
    event = row()
    assert (event.summary, event.rrule) == ("Weekly sync", "FREQ=WEEKLY;WKST=SU")
    assert event.dtstart == DAY + timedelta(hours=3, minutes=15)
    assert json.loads(event.recurrence_exdates) == [
        (DAY + timedelta(days=21, hours=3, minutes=15)).strftime("%Y-%m-%dT%H:%M")]


def test_a_called_off_occurrence_is_a_skipped_one(synced):
    synced(SERIES.replace("SUMMARY:Weekly sync (moved)", "SUMMARY:Weekly sync\nSTATUS:CANCELLED"))
    pull()
    assert (DAY + timedelta(days=7, hours=3, minutes=15)).strftime("%Y-%m-%dT%H:%M") in \
        json.loads(row().recurrence_exdates)


def test_an_occurrence_past_a_clock_change_is_skipped_on_both_sides(synced):
    """New York is an hour nearer UTC in July. Pantheon repeats a series on its
    UTC times, so its name for that occurrence is an hour off the instant."""
    text = ("BEGIN:VCALENDAR\nVERSION:2.0\nBEGIN:VEVENT\nUID:u1\nSUMMARY:S\n"
            "DTSTART;TZID=America/New_York:20270105T090000\nDTEND;TZID=America/New_York:20270105T100000\n"
            "RRULE:FREQ=WEEKLY\nEXDATE;TZID=America/New_York:20270706T090000\nEND:VEVENT\nEND:VCALENDAR\n")
    event = {"uid": "u1", "summary": "S", "description": "", "location": "",
             "dtstart": datetime(2027, 1, 5, 14), "dtend": datetime(2027, 1, 5, 15), "all_day": False,
             "is_utc": True, "rrule": "FREQ=WEEKLY", "recurrence_exdates": ["2027-07-06T14:00"]}
    from src.ical_in_place import edit
    assert edit(text, event) == text
    event["recurrence_exdates"].append("2027-07-13T14:00")
    assert "EXDATE;TZID=America/New_York:20270713T090000" in edit(text, event)


def test_a_zone_nobody_here_knows_a_uid_with_a_comma_and_listed_days_are_kept():
    """Read back by the server's own reader of them, whatever ours makes of it."""
    from src.ical_in_place import edit, main_event, read_fields
    text = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:a\\,b\r\nSUMMARY:x\r\n"
            "DTSTART;TZID=Office/HQ:20270706T090000\r\nDTEND;TZID=Office/HQ:20270706T100000\r\n"
            "RDATE;TZID=Office/HQ:20270713T090000\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
    there = read_fields(main_event(Calendar.from_ical(text).walk("VEVENT")), [])
    event = {**there, "uid": "a,b", "dtstart": there["dtstart"] + timedelta(hours=1), "dtend": there["dtend"] + timedelta(hours=1)}
    after = edit(text, event)
    assert "DTSTART;TZID=Office/HQ:20270706T100000" in after and "DTEND;TZID=Office/HQ:20270706T110000" in after
    assert "RDATE;TZID=Office/HQ:20270713T100000" in after
