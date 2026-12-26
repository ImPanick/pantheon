# SPDX-License-Identifier: AGPL-3.0-or-later
"""A change made on one occurrence of a repeating event, applied to the series.

The calendar and the calendar tool name an occurrence `{uid}::{its start}`, and
an edit made on one gives that occurrence's times. Kept as they came, they made
the series start there, and every occurrence before it was gone, here and on
the server the calendar is synced with. An occurrence's times say how far the
series moves: opened and saved with only its name changed, not at all.
"""

import json
import re
from datetime import datetime, timedelta


def _named(uid: str) -> datetime | None:
    if "::" not in (uid or ""):
        return None
    try:
        return datetime.fromisoformat(uid.split("::", 1)[1][:16])
    except ValueError:
        return None


def _nearest(event, to: datetime) -> datetime:
    """The occurrence of the series nearest to `to`."""
    from dateutil.rrule import rrulestr
    rule = rrulestr(re.sub(r"(UNTIL=\d{8}(?:T\d{6})?)Z", r"\1", event.rrule, flags=re.IGNORECASE),
                    dtstart=event.dtstart)
    around = [d for d in (rule.before(to, inc=True), rule.after(to, inc=True)) if d]
    return min(around, key=lambda d: abs(d - to), default=event.dtstart)


def times_for_the_series(event, uid: str, start: datetime | None, end: datetime | None,
                         all_day: bool | None = None) -> tuple[datetime | None, datetime | None]:
    """The start and the end the series takes when the occurrence `uid` names is
    given `start` and `end`. What comes in is given back as it is for an event
    that does not repeat, or when `uid` is the series itself."""
    named = _named(uid)
    if named is None or not (event.rrule or "").strip() or (start is None and end is None):
        return start, end
    try:
        # An undo names the occurrence as it was before the move it takes back,
        # so the series may have no occurrence there now.
        was = _nearest(event, named)
        if was.replace(second=0, microsecond=0) != named:
            was = _nearest(event, start or named)
        elif was != named and start == named:
            start = was          # the name leaves out the seconds
    except Exception:
        return start, end
    first, length = event.dtstart, event.dtend - event.dtstart
    if all_day and not event.all_day:
        # To whole days: counted from the day, not from the time it had.
        midnight = {"hour": 0, "minute": 0, "second": 0, "microsecond": 0}
        first, was = first.replace(**midnight), was.replace(**midnight)
    if start is None:
        return None, first + (end - was)
    begins = first + (start - was)
    return begins, None if end is None else begins + (end - start)


class SeriesStays(ValueError):
    """The series can't be moved that way. Its text is a sentence for the person."""


_DAYS = ("MO", "TU", "WE", "TH", "FR", "SA", "SU")


def _days_moved(said: str | None, by: timedelta) -> int:
    """How many days the date itself moves, on the clock `said` is written in:
    from 23:30 to 00:30 is one, from 9:00 to 11:00 none."""
    try:
        wall = datetime.fromisoformat(str(said or "").strip().replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return round(by / timedelta(days=1))
    return (wall.date() - (wall - by).date()).days


def _moved_rule(rule: str, by: timedelta, days: int) -> str:
    """The rule of a series that starts `by` later. Days of the week it names
    move with it, and so does the moment it ends. A rule that names days in a
    way that has no such move (the second Tuesday, the 15th) can't."""
    parts = [part.split("=", 1) for part in rule.split(";") if "=" in part]
    said = {name.upper(): value for name, value in parts}
    if days and {name for name in said if name.startswith("BY")} - {"BYHOUR", "BYMINUTE", "BYSECOND"}:
        named = [d.strip().upper() for d in said.get("BYDAY", "").split(",") if d.strip()]
        others = {name for name in said if name.startswith("BY")} - {"BYDAY", "BYHOUR", "BYMINUTE", "BYSECOND"}
        if others or said.get("FREQ", "").upper() != "WEEKLY" or any(d not in _DAYS for d in named):
            raise SeriesStays("This event repeats on days its rule names, so the whole series can't be moved to "
                              "another day. Change how it repeats instead.")
        moved = {(_DAYS.index(d) + days) % 7 for d in named}
        said["BYDAY"] = ",".join(d for n, d in enumerate(_DAYS) if n in moved)
    until = re.fullmatch(r"(\d{8})(T\d{6})?(Z?)", said.get("UNTIL", ""), re.IGNORECASE)
    if until and until.group(2):
        said["UNTIL"] = (datetime.strptime(until.group(1) + until.group(2).upper(), "%Y%m%dT%H%M%S") + by
                         ).strftime("%Y%m%dT%H%M%S") + until.group(3)
    elif until:
        said["UNTIL"] = (datetime.strptime(until.group(1), "%Y%m%d") + timedelta(days=days)).strftime("%Y%m%d")
    return ";".join(f"{name}={said[name.upper()]}" for name, _ in parts)


def move_with_it(event, by: timedelta, said: str | None = None, *, rule: bool = True) -> None:
    """What else moves when a series starts `by` later, `said` being its new
    start as it was given: the occurrences it skips, which are named by their
    time and would come back, and with `rule` the days and the end its rule
    names. Raises `SeriesStays`, with nothing changed."""
    if not by or not (event.rrule or "").strip():
        return
    if rule:
        event.rrule = _moved_rule(event.rrule, by, _days_moved(said, by))
    try:
        skipped = json.loads(event.recurrence_exdates or "[]")
        fmt = "%Y-%m-%d" if event.all_day else "%Y-%m-%dT%H:%M"
        moved = [(datetime.strptime(k[:10] if event.all_day else k[:16], fmt) + by).strftime(fmt)
                 for k in skipped]
    except (TypeError, ValueError):
        return
    if moved:
        event.recurrence_exdates = json.dumps(sorted(moved))
