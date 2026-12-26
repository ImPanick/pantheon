# SPDX-License-Identifier: AGPL-3.0-or-later
"""An If step works its conditions out beside the server, not in its way.

A condition can be a pattern read over a whole document, and a step can hold
twenty of them. Worked out on the event loop, one person's workflow kept every
other person waiting for as long as it took.

A real workflow through the real walker, with real patterns.
"""
import asyncio
import threading

import pytest

import src.workflow_logic as wl
from tests.helpers.walker_harness import (
    arrow, make_db, node, recording_scheduler, runs_of, seed_workflow)

pytestmark = pytest.mark.asyncio


async def test_the_conditions_are_worked_out_off_the_event_loop(monkeypatch, tmp_path):
    factory = make_db(monkeypatch, tmp_path / "if.db")
    seed_workflow(factory, [
        node("s", "Text", "set", fields=[{"name": "body", "type": "text", "value": "order #1234 " * 50}]),
        node("i", "An order?", "if", join="any", conditions=[
            {"left": "{{ steps.s.data.body }}", "op": "matches", "right": "(.?){20}order #\\d{9}"},
            {"left": "{{ steps.s.data.body }}", "op": "matches", "right": "order #\\d{4}"}]),
        node("y", "Tidy", "action", action="tidy_sessions"),
    ], [arrow("s", "i"), arrow("i", "y", "then")])
    where = []
    real = wl.choose_port

    def choose(step, ctx):
        where.append(threading.current_thread() is threading.main_thread())
        return real(step, ctx)
    monkeypatch.setattr(wl, "choose_port", choose)
    s = recording_scheduler()
    await s._execute_task("wf")
    assert [(r["status"], r["error"]) for r in runs_of(factory, "wf")] == [("success", None)]
    assert [c["name"] for c in s.calls] == ["Morning digest · Tidy"], "it went the way the conditions say"
    assert where == [False]
    await asyncio.sleep(0)
