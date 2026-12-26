# SPDX-License-Identifier: AGPL-3.0-or-later
"""A task set for 01:30 runs once on the day the clocks go back.

That day 01:30 comes twice. A *daily* task ran once; the same time written as
a cron expression ran at both, so a report or a mail went out twice. A cron
that names its hours runs at the first, as cron itself does; one that runs
every hour, or every few minutes of every hour, runs through both.
"""
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from src.task_scheduler import compute_next_run

ZONE = "America/Anchorage"          # clocks go back 2027-11-07 at 02:00


def _runs(cron, *, after, until):
    out = []
    while True:
        nxt = compute_next_run("cron", None, after=after, cron_expression=cron, tz_name=ZONE)
        if nxt >= until:
            return out
        local = nxt.replace(tzinfo=ZoneInfo("UTC")).astimezone(ZoneInfo(ZONE))
        out.append(local.strftime("%d %H:%M %Z"))
        after = nxt


NIGHT = dict(after=datetime(2027, 11, 7, 8, 30), until=datetime(2027, 11, 7, 11, 30))  # 00:30-02:30


@pytest.mark.parametrize("cron", ["30 1 * * *", "30 1,5 * * *", "30 1 7 11 *"])
def test_a_fixed_time_runs_at_the_first_of_the_two(cron):
    assert _runs(cron, **NIGHT) == ["07 01:30 AKDT"]


def test_a_quarter_hour_of_one_hour_is_not_run_through_again():
    assert _runs("*/30 1 * * *", **NIGHT) == ["07 01:00 AKDT", "07 01:30 AKDT"]


@pytest.mark.parametrize("cron, runs", [
    ("0 * * * *", ["07 01:00 AKDT", "07 01:00 AKST", "07 02:00 AKST"]),
    ("30 */1 * * *", ["07 01:30 AKDT", "07 01:30 AKST"]),
    ("@hourly", ["07 01:00 AKDT", "07 01:00 AKST", "07 02:00 AKST"]),
])
def test_an_hourly_task_keeps_its_hours(cron, runs):
    assert _runs(cron, **NIGHT) == runs


def test_the_day_after_and_the_day_they_go_forward_are_as_they_were():
    assert _runs("30 1 * * *", after=datetime(2027, 11, 8, 8), until=datetime(2027, 11, 9, 8)) == [
        "08 01:30 AKST"]
    assert _runs("30 2 * * *", after=datetime(2027, 3, 14, 9), until=datetime(2027, 3, 15, 12)) == [
        "14 03:00 AKDT", "15 02:30 AKDT"]
