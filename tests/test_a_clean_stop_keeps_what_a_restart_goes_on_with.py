# SPDX-License-Identifier: AGPL-3.0-or-later
"""A clean stop loses no more of a run than a crash does.

`B1896` made a restart go on with a webhook's queued run and with a workflow
from the step it was on, reading the rows as a killed process leaves them. A
server that is asked to stop (every update and every `docker compose up`)
cancels its runs instead, and each cancelled run wrote its own end: "Stopped
by user", the webhook's body dropped, the workflow over. Now `stop` ends the
runs, and each leaves what the next start goes on with; nothing says a person
stopped it. A run a person did stop stays stopped.
"""
import asyncio
import json
import re
from pathlib import Path

import pytest

import src.task_scheduler as ts
from src.event_bus import TRIGGER_SOURCE_WEBHOOK, WEBHOOK_PAYLOAD_FIELDS, build_trigger
from tests.helpers.walker_harness import make_db, records_of, recording_scheduler, runs_of, settle
from tests.test_a_restart_keeps_what_it_can import (
    _a_task, _mid_step, _the_next_process_starts,
)
from tests.test_a_workflow_with_no_model_runs_while_pantheon_is_open import (  # noqa: F401
    IDLE_WAIT, _someone_is_here, _tab_closes, _until, gate,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture()
def factory(monkeypatch, tmp_path):
    return make_db(monkeypatch, tmp_path / "stop.db")


async def _stops_cleanly(scheduler):
    """The shutdown hook's `stop`, then the loop's own end: every asyncio task
    still there is cancelled, as `asyncio.run` does."""
    await scheduler.stop()
    left = [t for t in asyncio.all_tasks()
            if t is not asyncio.current_task() and "_execute_task" in repr(t.get_coro())]
    for t in left:
        t.cancel()
    await asyncio.gather(*left, return_exceptions=True)


async def test_a_webhooks_queued_run_outlives_a_clean_stop(factory, gate):
    _a_task(factory)
    body = build_trigger(TRIGGER_SOURCE_WEBHOOK, "webhook", {"body": "the server is down"},
                         fields=WEBHOOK_PAYLOAD_FIELDS)
    first = recording_scheduler()
    await _someone_is_here()
    assert await first.run_task_now("hook", trigger=body, run_id="r1") is True
    await _until(lambda: [r["result"] for r in runs_of(factory, "hook")] == [IDLE_WAIT], "queued")
    await _stops_cleanly(first)

    second = await _the_next_process_starts()
    await _tab_closes()
    await settle(second)
    [run] = runs_of(factory, "hook")
    assert (run["id"], run["status"]) == ("r1", "success"), run
    [call] = second.calls
    assert "the server is down" in json.dumps(call["trigger"])


async def test_a_workflow_goes_on_from_its_step_after_a_clean_stop(factory):
    first = await _mid_step(factory)
    await _stops_cleanly(first)

    second = await _the_next_process_starts()
    [run] = runs_of(factory, "wf")
    assert (run["status"], run["result"]) == ("waiting", ts.RESTART_PARKED), run
    assert {r["node_id"]: r["status"] for r in records_of(factory, run["id"])} == {
        "fetch": "success", "brief": "waiting"}
    await second._check_due_tasks()
    await settle(second)
    [run] = runs_of(factory, "wf")
    assert run["status"] == "success", run
    assert [c["name"] for c in second.calls] == ["Morning digest · Brief me",
                                                 "Morning digest · File it"]


async def test_a_plain_run_a_stop_ends_is_not_said_to_be_the_persons_doing(factory):
    _a_task(factory, "t", trigger_type="schedule", task_type="llm", prompt="p", action=None,
            schedule="daily", scheduled_time="08:00")
    begun = asyncio.Event()

    async def slow(task, run_id):
        begun.set()
        await asyncio.sleep(30)
    first = recording_scheduler({"Tidy": slow})
    assert await first.run_task_now("t", force=True) is True
    await asyncio.wait_for(begun.wait(), 5)
    await _stops_cleanly(first)
    [run] = runs_of(factory, "t")
    assert (run["status"], run["result"]) == ("aborted", "Server restarted while task was running")


async def test_a_run_a_person_stopped_stays_stopped(factory):
    first = await _mid_step(factory)
    assert await first.stop_task("wf") is True
    await _stops_cleanly(first)
    await _the_next_process_starts()
    [run] = runs_of(factory, "wf")
    assert (run["status"], run["result"]) == ("aborted", ts.STOPPED_BY_USER)


async def test_the_duties_are_given_up_after_the_runs_have_ended():
    app = (Path(__file__).resolve().parent.parent / "app.py").read_text(encoding="utf-8")
    hook = app[app.index("async def _shutdown_event"):]
    order = re.findall(r"await (task_scheduler|_leader)\.stop\(\)", hook)
    assert order == ["task_scheduler", "_leader"], (
        "the copy that takes the lease goes on with the runs this one left")
