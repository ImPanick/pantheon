# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2943`. A repeating event opened from one of its later days keeps its first ones.

The event form and a drag name the occurrence they were made on and send that
occurrence's times. They were stored as the series' own, so a new title saved
from the fifth Tuesday made the series start there. The form also had no name
for most repeat rules and saved those as "does not repeat".
"""

import asyncio
import json
import shutil
import subprocess
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

import core.database as db
import routes.calendar_routes as calendar_routes

FIRST = datetime(2026, 6, 2, 17, 0)
UTILS = Path(__file__).resolve().parents[1] / "static" / "js" / "calendar" / "utils.js"


@pytest.fixture
def calendar(monkeypatch, tmp_path):
    from sqlalchemy import create_engine
    from sqlalchemy.orm import sessionmaker
    engine = create_engine(f"sqlite:///{tmp_path / 'c.db'}", connect_args={"check_same_thread": False})
    db.Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, autoflush=False)
    monkeypatch.setattr(calendar_routes, "SessionLocal", factory)
    monkeypatch.setattr(db, "SessionLocal", factory)
    monkeypatch.setattr(calendar_routes, "_require_user", lambda _request: "ada")
    session = factory()
    session.add(db.CalendarCal(id="c", owner="ada", name="Mine", source="local"))
    session.add(db.CalendarEvent(uid="s", calendar_id="c", summary="Sync", dtstart=FIRST,
                                 dtend=FIRST + timedelta(hours=1), is_utc=True, rrule="FREQ=WEEKLY",
                                 recurrence_exdates=json.dumps(["2026-06-16T17:00"])))
    session.commit()
    session.close()
    return factory


def occurrence(n: int) -> datetime:
    return FIRST + timedelta(weeks=n)


def named(n: int) -> str:
    return f"s::{occurrence(n):%Y-%m-%dT%H:%M}"


def save(uid: str, **fields):
    """The route the form and a drag save through."""
    router = calendar_routes.setup_calendar_routes()
    route = next(r for r in router.routes if r.path.endswith("/events/{uid}") and "PUT" in r.methods)
    asyncio.run(route.endpoint(request=SimpleNamespace(state=SimpleNamespace(current_user="ada")), uid=uid, data=calendar_routes.EventUpdate(**fields)))


def tool(**args):
    from src.tools.calendar import do_manage_calendar
    return asyncio.run(do_manage_calendar(json.dumps({"action": "update_event", **args}), owner="ada"))


def stored(factory):
    session = factory()
    event = session.query(db.CalendarEvent).filter_by(uid="s").one()
    session.close()
    return event


def iso(when: datetime) -> str:
    return when.isoformat() + "Z"


@pytest.mark.parametrize("by", [save, lambda uid, **f: tool(uid=uid, **f)], ids=["form", "tool"])
def test_a_new_title_from_a_later_day_leaves_the_first_ones(calendar, by):
    by(named(4), summary="Renamed", dtstart=iso(occurrence(4)), dtend=iso(occurrence(4) + timedelta(hours=1)))
    event = stored(calendar)
    assert event.summary == "Renamed"
    assert (event.dtstart, event.dtend) == (FIRST, FIRST + timedelta(hours=1))
    assert json.loads(event.recurrence_exdates) == ["2026-06-16T17:00"]


@pytest.mark.parametrize("by", [save, lambda uid, **f: tool(uid=uid, **f)], ids=["form", "tool"])
def test_a_later_day_moved_moves_the_series_as_far(calendar, by):
    later = occurrence(4) + timedelta(days=1, hours=2)
    by(named(4), dtstart=iso(later), dtend=iso(later + timedelta(minutes=30)))
    event = stored(calendar)
    assert event.dtstart == FIRST + timedelta(days=1, hours=2)
    assert event.dtend - event.dtstart == timedelta(minutes=30)
    assert json.loads(event.recurrence_exdates) == ["2026-06-17T19:00"], "a skipped day came back"


def test_taking_the_move_back_puts_the_series_where_it_was(calendar):
    later = occurrence(4) + timedelta(days=1)
    save(named(4), dtstart=iso(later), dtend=iso(later + timedelta(hours=1)))
    save(named(4), dtstart=iso(occurrence(4)), dtend=iso(occurrence(4) + timedelta(hours=1)))
    assert stored(calendar).dtstart == FIRST


def test_a_later_end_on_one_day_makes_each_longer(calendar):
    save(named(3), dtend=iso(occurrence(3) + timedelta(hours=2)))
    event = stored(calendar)
    assert (event.dtstart, event.dtend) == (FIRST, FIRST + timedelta(hours=2))


@pytest.mark.parametrize("by", [save, lambda uid, **f: tool(uid=uid, **f)], ids=["form", "tool"])
@pytest.mark.parametrize("rule, moved, after", [
    ("FREQ=WEEKLY;BYDAY=TU,SU", timedelta(days=1), "FREQ=WEEKLY;BYDAY=MO,WE"),
    ("FREQ=WEEKLY;BYDAY=TU", timedelta(hours=2), "FREQ=WEEKLY;BYDAY=TU"),
    ("FREQ=WEEKLY;INTERVAL=2;BYDAY=TU", timedelta(days=14), "FREQ=WEEKLY;INTERVAL=2;BYDAY=TU"),
    ("FREQ=WEEKLY;BYDAY=TU;UNTIL=20260804T170000Z", timedelta(days=1, hours=1), "FREQ=WEEKLY;BYDAY=WE;UNTIL=20260805T180000Z"),
    ("FREQ=WEEKLY;UNTIL=20260804", timedelta(days=-1), "FREQ=WEEKLY;UNTIL=20260803"),
])
def test_the_days_and_the_end_a_rule_names_move_with_it(calendar, by, rule, moved, after):
    from dateutil.rrule import rrulestr
    db_ = calendar()
    db_.query(db.CalendarEvent).update({"rrule": rule})
    db_.commit()
    def days(event):
        return list(rrulestr(event.rrule.replace("Z", ""), dtstart=event.dtstart).xafter(event.dtstart, count=8, inc=True))
    before = days(stored(calendar))
    later = occurrence(4) + moved
    by(named(4), dtstart=iso(later), dtend=iso(later + timedelta(hours=1)), rrule=rule)
    event = stored(calendar)
    assert event.rrule == after
    assert days(event) == [d + moved for d in before], "an occurrence was lost or came back"
    db_.close()


@pytest.mark.parametrize("rule", ["FREQ=MONTHLY;BYDAY=1TU", "FREQ=MONTHLY;BYMONTHDAY=2"])
def test_a_rule_with_no_such_move_says_so_and_nothing_changes(calendar, rule):
    from fastapi import HTTPException
    db_ = calendar()
    db_.query(db.CalendarEvent).update({"rrule": rule})
    db_.commit()
    later = FIRST + timedelta(days=1)
    with pytest.raises(HTTPException) as refused:
        save("s", dtstart=iso(later), dtend=iso(later + timedelta(hours=1)))
    assert refused.value.status_code == 400 and "Change how it repeats" in refused.value.detail
    assert "Change how it repeats" in tool(uid="s", dtstart=iso(later))["error"]
    event = stored(calendar)
    assert (event.dtstart, event.rrule) == (FIRST, rule)
    save("s", dtstart=iso(FIRST + timedelta(hours=1)), dtend=iso(FIRST + timedelta(hours=2)))
    assert stored(calendar).dtstart == FIRST + timedelta(hours=1), "a later hour on the same day is fine"
    db_.close()


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_form_says_only_what_was_changed_of_when_an_event_is():
    script = f"""
        import {{ whenFields, _shiftDT }} from {json.dumps(UTILS.as_uri())};
        const was = {{date: '2026-06-02', dateEnd: '2026-06-02', start: '10:00', end: '11:00', allDay: false}};
        console.log(JSON.stringify([whenFields({{...was}}, was), whenFields({{...was, start: '09:00'}}, was),
            whenFields({{...was, date: '2026-12-02', dateEnd: '2026-12-02'}}, null),
            whenFields({{...was, allDay: true, dateEnd: '2026-06-03'}}, was),
            _shiftDT('2026-12-27T02:00:00Z', 1), _shiftDT('2026-12-27T02:00:00', 1)]));"""
    import os
    said = json.loads(subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True,
                                     check=True, env={**os.environ, "TZ": "America/Anchorage"}).stdout)
    assert said[0] == {}
    assert said[1] == {"dtstart": "2026-06-02T09:00:00-08:00", "dtend": "2026-06-02T11:00:00-08:00", "all_day": False}
    assert said[2]["dtstart"] == "2026-12-02T10:00:00-09:00"
    assert said[3] == {"dtstart": "2026-06-02", "dtend": "2026-06-03", "all_day": True}
    assert said[4:] == ["2026-12-28T02:00:00Z", "2026-12-28T02:00:00"]


def test_made_an_all_day_event_it_still_starts_when_it_did():
    event = SimpleNamespace(dtstart=FIRST, dtend=FIRST + timedelta(hours=1), rrule="FREQ=WEEKLY", all_day=False)
    day = datetime(2026, 6, 30)
    from src.calendar_series import times_for_the_series
    assert times_for_the_series(event, named(4), day, day + timedelta(days=1), True) == (
        datetime(2026, 6, 2), datetime(2026, 6, 3))


def test_the_series_and_an_event_that_does_not_repeat_take_the_times_given():
    event = SimpleNamespace(dtstart=FIRST, dtend=FIRST + timedelta(hours=1), rrule="FREQ=WEEKLY", all_day=False)
    given = (datetime(2027, 1, 1, 9), datetime(2027, 1, 1, 10))
    from src.calendar_series import times_for_the_series
    assert times_for_the_series(event, "s", *given) == given
    event.rrule = ""
    assert times_for_the_series(event, named(4), *given) == given


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_form_keeps_a_repeat_rule_it_has_no_name_for():
    script = f"""
import {{ ownRuleOption }} from {json.dumps(UTILS.as_uri())};
const esc = (s) => String(s).replace(/"/g, '&quot;');
console.log(JSON.stringify(['', null, 'FREQ=WEEKLY', 'FREQ=WEEKLY;BYDAY=TU'].map(r => ownRuleOption(r, esc))));
"""
    said = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(said.stdout) == [
        "", "", "", '<option value="FREQ=WEEKLY;BYDAY=TU" selected>As it repeats now</option>']
