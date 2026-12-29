# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2944` beside `B3062`. A chat's reply that is carrying out a plan, when
Pantheon is told to stop.

Told to stop, Pantheon ends its replies in progress so that each is saved. A
plan waiting in one of them for a long job on a machine tells that apart from
the person's Stop by `host_jobs.leaving()`, which was said only once the web
server had let go of the page: by then the reply had been ended, and the plan
with it, as if the person had stopped it. A real job, a real plan; the reply is
a run of `agent_runs`, as a chat's is.
"""
import sys

import pytest

from tests.test_a_job_on_a_host_is_followed_to_its_end import _walk

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="its machine is a Linux one")

BODY = r'''
from src import agent_runs as R

async def main():
    box["task"] = None
    async def reply():
        yield "data: {}\n\n"
        await begin([step("one", "; sleep 1.5; echo upgraded"), step("two")])
    run = R.start("chat-1", reply())
    await until(lambda: ran() == ["one"] and job()["state"] == "running")
    END
    out["then"] = newest()["state"]
    J._leaves, P._BEGAN = False, P._now()
    P._running.clear(), P._let_go.clear(), J._here.clear()
    async with pantheon_is_back():
        await until(lambda: newest()["state"] != "running" and (told or not CARRIED))
    out.update(plan=newest(), ran=ran())
'''


def test_a_plan_goes_on_after_the_restart(tmp_path):
    out = _walk(tmp_path, BODY.replace("END", 'await R._wind_down(0)').replace("CARRIED", "True"))
    assert out["then"] == "running", "nobody stopped it"
    assert out["plan"]["state"] == "done" and out["ran"] == ["one", "two"], out


def test_the_persons_stop_still_stops_it(tmp_path):
    out = _walk(tmp_path, BODY.replace(
        "END", 'assert R.stop("chat-1", run.run_id); await until(lambda: newest()["state"] != "running")').replace("CARRIED", "False"))
    assert out["then"] == "stopped" and out["ran"] == ["one"], out
