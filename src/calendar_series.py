# SPDX-License-Identifier: AGPL-3.0-or-later
"""A change made on one occurrence of a repeating event, applied to the series.

The calendar and the calendar tool name an occurrence `{uid}::{its start}`, and
an edit made on one gives that occurrence's times. Kept as they came, they made
the series start there, and every occurrence before it was gone, here and on
the server the calendar is synced with. An occurrence's times say how far the
series moves: opened and saved with only its name changed, not at all.
"""

import json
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
    import re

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


def move_what_is_skipped(event, by: timedelta) -> None:
    """The occurrences a series skips are named by their time, so when the
    series moves their names move with it, or they would come back."""
    if not by or not (event.rrule or "").strip():
        return
    try:
        skipped = json.loads(event.recurrence_exdates or "[]")
        fmt = "%Y-%m-%d" if event.all_day else "%Y-%m-%dT%H:%M"
        moved = [(datetime.strptime(k[:10] if event.all_day else k[:16], fmt) + by).strftime(fmt)
                 for k in skipped]
    except (TypeError, ValueError):
        return
    if moved:
        event.recurrence_exdates = json.dumps(sorted(moved))
