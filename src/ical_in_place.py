# SPDX-License-Identifier: AGPL-3.0-or-later
"""Read what Pantheon keeps of an event on a CalDAV server, and change just
that, in the server's own copy.

Pantheon keeps ten things about an event. The server's copy holds more: the
guests and their answers, the organizer, alarms, the time zone, the meeting
link, occurrences somebody moved, and whatever another app put there. `edit`
changes the lines of the things that changed and leaves every other line as
the server sent it, byte for byte.

`main_event` and `read_fields` are also how the pull reads an event, so the
two halves of the sync agree on what an event says: a field written nowhere is
one the pull would read back as it stands here.
"""

import json
import re
from datetime import datetime, timedelta, timezone

_KEY_DAY = "%Y-%m-%d"
_KEY_MINUTE = "%Y-%m-%dT%H:%M"


class CannotEdit(ValueError):
    """The server's copy can't be read well enough to change one part of it."""


def main_event(events):
    """The one an event's row here stands for: the event or series itself, not
    an occurrence of it that was moved. A person invited to one occurrence only
    has that occurrence and nothing else, and then it is that one."""
    events = list(events)
    return next((e for e in events if e.get("recurrence-id") is None), events[0] if events else None)


def _wall_and_offset(start):
    """A start's own clock time and how far that clock is from UTC."""
    if isinstance(start, datetime):
        return start.replace(tzinfo=None), start.utcoffset() or timedelta(0)
    return datetime(start.year, start.month, start.day), timedelta(0)


def _occurrence_key(when, start) -> str:
    """The name Pantheon gives the occurrence at `when` in a series starting at
    `start`. It repeats a series on its UTC times, so an occurrence past a
    clock change is counted from the start's offset, not from its own."""
    if not isinstance(start, datetime):
        return when.strftime(_KEY_DAY)
    _, offset = _wall_and_offset(start)
    if not isinstance(when, datetime):
        when = datetime.combine(when, start.timetz())
    elif when.tzinfo is not None and start.tzinfo is not None:
        when = when.astimezone(start.tzinfo)
    return (when.replace(tzinfo=None) - offset).strftime(_KEY_MINUTE)


def _dates(event, name: str) -> list:
    found = event.get(name)
    if found is None:
        return []
    return [d.dt for one in (found if isinstance(found, list) else [found]) for d in one.dts
            if not isinstance(d.dt, tuple)]


def read_fields(event, others=()) -> dict | None:
    """What Pantheon keeps of `event`. `others` are the occurrences of it that
    stand on their own: one that was called off counts as skipped. None when it
    has no start."""
    from routes.calendar_routes import _ensure_positive_duration
    from src.caldav_sync import _to_utc_naive

    if event.get("dtstart") is None:
        return None
    start = event["dtstart"].dt
    start_at, all_day = _to_utc_naive(start)
    if event.get("dtend") is not None:
        end_at, _ = _to_utc_naive(event["dtend"].dt)
    elif event.get("duration") is not None:
        end_at = start_at + event["duration"].dt
    else:
        end_at = start_at + (timedelta(days=1) if all_day else timedelta(hours=1))
    skipped = {_occurrence_key(d, start) for d in _dates(event, "exdate")}
    skipped |= {_occurrence_key(o["recurrence-id"].dt, start) for o in others
                if o.get("recurrence-id") is not None
                and str(o.get("status", "")).upper() == "CANCELLED"}
    return {
        "summary": str(event.get("summary", "")),
        "description": str(event.get("description", "")),
        "location": str(event.get("location", "")),
        "dtstart": start_at,
        # A synced event that ends as it starts (some apps write a one-day
        # event so) would be stored with no length and never listed.
        "dtend": _ensure_positive_duration(start_at, end_at, all_day),
        "all_day": all_day,
        # Whether the source named a zone we converted from. An all-day event
        # has none.
        "is_utc": not all_day and start.tzinfo is not None,
        "rrule": event["rrule"].to_ical().decode() if event.get("rrule") else "",
        "recurrence_exdates": sorted(skipped),
    }


#: The things `read_fields` gives, which are all that Pantheon writes.
FIELDS = ("summary", "description", "location", "dtstart", "dtend", "all_day", "is_utc", "rrule",
          "recurrence_exdates")


def _same(name: str, a, b) -> bool:
    if name == "recurrence_exdates":
        return set(a or []) == set(b or [])
    if name == "rrule":
        return (a or "").upper() == (b or "").upper()
    return (a or "") == (b or "") if name in {"summary", "description", "location"} else a == b


def changed_fields(here: dict, there: dict) -> set:
    """The names of what `here` says differently from `there`."""
    return {name for name in FIELDS if name in here and not _same(name, here[name], there.get(name))}


def as_seen(fields: dict) -> str:
    """`fields` as the row keeps them: what the server's copy says, for the next push."""
    return json.dumps({name: fields[name].isoformat() if isinstance(fields[name], datetime) else fields[name]
                       for name in FIELDS if name in fields})


def seen_from(kept: str | None) -> dict | None:
    """The fields `as_seen` kept. None when there are none that can be read."""
    try:
        seen = json.loads(kept or "")
        return {**seen, "dtstart": datetime.fromisoformat(seen["dtstart"]),
                "dtend": datetime.fromisoformat(seen["dtend"])}
    except (KeyError, TypeError, ValueError):
        return None


# ── The text ──


class _Line:
    """One property, with its folded lines as they were sent."""

    __slots__ = ("name", "raw", "text")

    def __init__(self, raw: str):
        self.raw = raw
        self.text = re.sub(r"\r?\n[ \t]", "", raw).rstrip("\r\n")
        self.name = re.split(r"[;:]", self.text, maxsplit=1)[0].upper()


def _lines(text: str) -> list:
    return [_Line(raw) for raw in re.findall(r"[^\n]*(?:\n(?=[ \t])[^\n]*)*(?:\n|\Z)", text) if raw.strip()]


def _events_in(lines: list) -> list:
    """Where each event of the calendar begins and ends in `lines`."""
    found, open_, began = [], [], None
    for i, line in enumerate(lines):
        if line.name == "BEGIN":
            open_.append(line.text.split(":", 1)[-1].strip().upper())
            if open_ == ["VCALENDAR", "VEVENT"]:
                began = i
        elif line.name == "END":
            if open_ == ["VCALENDAR", "VEVENT"]:
                found.append((began, i))
            if open_:
                open_.pop()
    return found


def _own_lines(lines: list, span: tuple) -> dict:
    """An event's own lines by their place, without those of its alarms."""
    own, depth = {}, 0
    for i in range(span[0] + 1, span[1]):
        if lines[i].name == "BEGIN":
            depth += 1
        elif lines[i].name == "END":
            depth -= 1
        elif not depth:
            own[i] = lines[i]
    return own


def _written(name: str, value) -> str:
    """`value` as the line of property `name`, folded as the standard says."""
    from icalendar import Event
    event = Event()
    event.add(name, value)
    return "".join(line + "\r\n" for line in event.to_ical().decode("utf-8").split("\r\n")
                   if line and not re.match(r"(BEGIN|END):VEVENT$", line))


def _written_time(name: str, wall_or_date, like) -> str:
    """A time written in the zone `like` was written in, under the same zone
    name, so it still points at the definition the server's copy carries."""
    zone = getattr(like, "params", {}).get("TZID") if like is not None else None
    if zone and isinstance(wall_or_date, datetime) and wall_or_date.tzinfo is None:
        quoted = f'"{zone}"' if re.search(r"[:;,]", str(zone)) else zone
        return f"{name.upper()};TZID={quoted}:{wall_or_date:%Y%m%dT%H%M%S}\r\n"
    return _written(name, wall_or_date)


def _time_line(name: str, at: datetime, fields: dict, like) -> str:
    """The start or the end `fields` gives, said the way `like` was said."""
    if fields.get("all_day"):
        return _written(name, at.date())
    if not fields.get("is_utc"):
        return _written_time(name, at, like)     # with the zone's name, also one nobody here knows
    was = like.dt if like is not None else None
    instant = at.replace(tzinfo=timezone.utc)
    if isinstance(was, datetime) and was.tzinfo is not None and like.params.get("TZID"):
        return _written_time(name, instant.astimezone(was.tzinfo).replace(tzinfo=None), like)
    return _written(name, instant)


def _moved(prop, by: timedelta):
    return [d.dt + by for one in (prop if isinstance(prop, list) else [prop]) for d in one.dts]


def edit(text: str, event: dict, seen: dict | None = None) -> str:
    """The server's copy with what changed here changed in it.

    `event` is the event as it stands here, by `FIELDS` and its `uid`. `seen` is
    what the server's copy said when it was last read, where that is known: then
    only what was changed here since is written, and what somebody else changed on
    the server meanwhile stays. Without it, whatever differs is written.

    Gives the new text, which is `text` itself when there is nothing to write.
    Raises `CannotEdit` rather than writing over a copy it can't read.
    """
    from icalendar import Calendar

    uid = event["uid"]
    try:
        events = [c for c in Calendar.from_ical(text).walk("VEVENT") if str(c.get("uid", "")) == uid]
        main = main_event(events)
        others = [e for e in events if e is not main]
        there = read_fields(main, others) if main is not None else None
    except Exception as e:
        raise CannotEdit(f"the server's copy can't be read ({e})") from e
    lines = _lines(text)
    spans = [s for s in _events_in(lines)
             if any(line.name == "UID" and re.sub(r"\\(.)", r"\1", line.text.split(":", 1)[-1].strip()) == uid
                    for line in _own_lines(lines, s).values())]
    if there is None or len(spans) != len(events):
        raise CannotEdit("the server's copy can't be read as an event")

    change = changed_fields(event, seen or there) & changed_fields(event, there)
    if not change:
        return text
    then = {**there, **{name: event[name] for name in change}}

    places = {id(e): s for e, s in zip(events, spans, strict=True)}
    own = _own_lines(lines, places[id(main)])
    gone: set = set()        # places in `lines` that are not written again
    said: dict = {}          # what is written in place of a line
    added: list = []         # what is written after the event's last own line

    def put(name: str, *new: str) -> None:
        old = [i for i, line in own.items() if line.name == name and i not in gone]
        gone.update(old)
        if old:
            said.setdefault(old[0], []).extend(new)
        else:
            added.extend(new)

    for name in ("summary", "description", "location"):
        if name in change:
            put(name.upper(), *([_written(name, then[name])] if then[name] or name == "summary" else []))
    if "description" in change:
        put("X-ALT-DESC")    # the same description as a web page, which would still say the old one

    timed = bool(change & {"dtstart", "dtend", "all_day", "is_utc"})
    kind_changed = then["all_day"] != there["all_day"] or then["is_utc"] != there["is_utc"]
    start_was = main["dtstart"].dt
    start_line = None
    if timed:
        if kind_changed or "dtstart" in change:
            start_line = _time_line("dtstart", then["dtstart"], then, main["dtstart"])
            put("DTSTART", start_line)
        if kind_changed or main.get("dtend") is None or "dtend" in change:
            put("DTEND", _time_line("dtend", then["dtend"], then, main.get("dtend") or main["dtstart"]))
            put("DURATION")

    if "rrule" in change:
        try:
            put("RRULE", *([_written_rule(then["rrule"])] if then["rrule"] else []))
        except Exception as e:
            raise CannotEdit(f"the repeat rule can't be written ({e})") from e

    dropped: list = []       # occurrences on their own that go
    if there["rrule"] and not then["rrule"] and main.get("rdate") is None:
        # It repeats no longer, so it has no occurrences to skip or to move.
        put("EXDATE")
        dropped = others
    else:
        start_now = start_was if start_line is None else _start_of(start_line, main["dtstart"])
        wall_was, wall_now = _wall_and_offset(start_was)[0], _wall_and_offset(start_now)[0]
        by = timedelta(0) if kind_changed else wall_now - wall_was
        have = set(there["recurrence_exdates"])
        if by and (there["rrule"] or main.get("rdate") is not None):
            # The whole series moved. What was skipped or moved on its own in it
            # is named by the time it had, so its name moves along.
            for place, line in own.items():
                if line.name in {"EXDATE", "RDATE"} and place not in gone:
                    said[place] = [_shifted(line, by)]
                    gone.add(place)
            for other in others:
                for place, line in _own_lines(lines, places[id(other)]).items():
                    if line.name == "RECURRENCE-ID":
                        said[place] = [_shifted(line, by)]
                        gone.add(place)
            fmt = _KEY_DAY if there["all_day"] else _KEY_MINUTE
            utc_by = then["dtstart"] - there["dtstart"]
            have = {(datetime.strptime(k, fmt) + utc_by).strftime(fmt) for k in have}
        else:
            utc_by = timedelta(0)
        skipped = then["recurrence_exdates"] if "recurrence_exdates" in change else []
        for key in sorted(set(skipped or []) - have):
            try:
                at = datetime.strptime(key[:10] if then["all_day"] else key[:16],
                                       _KEY_DAY if then["all_day"] else _KEY_MINUTE)
            except ValueError:
                continue
            if then["all_day"]:
                added.append(_written("exdate", at.date()))
            elif not then["is_utc"]:
                added.append(_written_time("EXDATE", at, main["dtstart"]))
            elif isinstance(start_now, datetime) and main["dtstart"].params.get("TZID"):
                added.append(_written_time("EXDATE", at + _wall_and_offset(start_now)[1], main["dtstart"]))
            else:
                added.append(_written("exdate", at.replace(tzinfo=timezone.utc)))
            # Skipped here, so an occurrence that stood on its own goes with it.
            dropped += [o for o in others if o.get("recurrence-id") is not None
                        and _key_after(o["recurrence-id"].dt, start_was, utc_by, there["all_day"]) == key[:16]]

    for event_gone in dropped:
        gone.update(range(places[id(event_gone)][0], places[id(event_gone)][1] + 1))
        for place in range(places[id(event_gone)][0], places[id(event_gone)][1] + 1):
            said.pop(place, None)

    now = datetime.now(timezone.utc).replace(microsecond=0)
    for name in ("DTSTAMP", "LAST-MODIFIED"):
        if name == "DTSTAMP" or main.get(name) is not None:
            put(name, _written(name, now))
    if main.get("sequence") is not None and (timed or change & {"rrule", "recurrence_exdates"}):
        put("SEQUENCE", f"SEQUENCE:{int(main['sequence']) + 1}\r\n")

    last = max(own, default=places[id(main)][0])
    newline = "\r\n" if "\r\n" in text else "\n"
    out: list = []
    for i, line in enumerate(lines):
        if i not in gone:
            out.append(line.raw if line.raw.endswith("\n") else line.raw + newline)
        out += [new.replace("\r\n", newline) for new in said.get(i, ())]
        if i == last:
            out += [new.replace("\r\n", newline) for new in added]
    return "".join(out)


def _written_rule(rule: str) -> str:
    from icalendar.prop import vRecur
    return _written("rrule", vRecur.from_ical(rule))


def _start_of(line: str, was):
    """The start `line` says, in the zone the old one was in."""
    from icalendar import Event
    zone = was.dt.tzinfo if isinstance(was.dt, datetime) else None
    start = Event.from_ical("BEGIN:VEVENT\r\n" + line + "END:VEVENT\r\n")["dtstart"].dt
    if zone is not None and isinstance(start, datetime) and "TZID=" in line:
        return start.replace(tzinfo=zone)
    return start


def _key_after(occurrence, start, by: timedelta, all_day: bool) -> str:
    fmt = _KEY_DAY if all_day else _KEY_MINUTE
    return (datetime.strptime(_occurrence_key(occurrence, start), fmt) + by).strftime(fmt)


def _shifted(line: _Line, by: timedelta) -> str:
    """A line of dates with each of them moved, and nothing else in it changed."""
    head, _, dates = line.text.partition(":") if '"' not in line.text else _after_quotes(line.text)

    def move(found) -> str:
        day, time, z = found.group(1), found.group(2), found.group(3)
        if time:
            return (datetime.strptime(day + time, "%Y%m%dT%H%M%S") + by).strftime("%Y%m%dT%H%M%S") + z
        return (datetime.strptime(day, "%Y%m%d") + by).strftime("%Y%m%d")

    moved = re.sub(r"(\d{8})(T\d{6})?(Z?)", move, dates)
    return _folded(f"{head}:{moved}")


def _after_quotes(text: str) -> tuple:
    at = re.match(r'(?:[^":]|"[^"]*")*', text).end()
    return text[:at], ":", text[at + 1:]


def _folded(text: str) -> str:
    from icalendar.parser import Contentline
    return Contentline(text).to_ical().decode("utf-8").rstrip("\r\n") + "\r\n"
