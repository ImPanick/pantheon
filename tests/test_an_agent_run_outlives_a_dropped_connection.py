# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P38 fault test (`B2602`): the network drops while the Code chat's
agent is at work, and nothing it did or said is lost.

The Code chat streams its run over one connection (`POST /api/chat_stream`)
and, when that connection drops, picks the run back up with
`GET /api/chat/resume/<session>` (`static/js/codeChat.js`, `_streamOnce`).
Both read the same detached run (`src/agent_runs.py`): the run is not the
connection, so it goes on with nobody watching, and a reconnect replays it
from its first event.

What is pinned here, driven through the real `agent_runs` with a run that does
real work in a real workstation daemon (`tests/helpers/workstation_daemon.py`):
  * the connection dropping mid-run (the reader closed while it waits for the
    next event, as Starlette closes a stream whose client went) does not stop
    the run: its write to the workstation lands and it reaches its end;
  * the reconnect gets every event of the run once, in order, from the first,
    including the ones sent while nobody was connected, and ends;
  * a reconnect while the run is still going gets the past and then the rest
    live, with nothing missing at the seam;
  * once the run is over, the reconnect finds no run in flight, which is how
    the page knows to load the saved reply instead (`res.status === 404`).

That the Code chat takes the resume route after a drop is pinned by
`tests/test_the_code_chat_offers_its_next_step_and_runs_until_done.py`.
"""
from __future__ import annotations

import asyncio

import pytest

from tests.helpers.workstation_daemon import running_workstation


@pytest.fixture(autouse=True)
def _fresh():
    from src import agent_runs as AR
    AR._RUNS.clear()
    yield
    AR._RUNS.clear()


def _ev(n: int) -> str:
    return f"data: {{\"n\": {n}}}\n\n"


async def _workstation_run(client, acct, path, gate: asyncio.Event, finish: asyncio.Event,
                           total: int = 8):
    """An agent run as the stream sees it: events, a real file write in the
    middle, more events, and the end once `finish` is set."""
    for n in range(total):
        if n == 3:
            await gate.wait()   # the connection has dropped by now
            await client.write(acct, path, b"written while nobody watched\n", make_dirs=True)
        yield _ev(n)
        await asyncio.sleep(0.01)
    await finish.wait()
    yield "data: [DONE]\n\n"


async def _setup(ws):
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_client import WorkstationClient, account_for
    client = WorkstationClient(ws.url, ws.token)
    acct = account_for("ann")
    await client.ensure(acct)
    home = await _home_path(client, acct)
    return client, acct, f"{home}/projects/demo/out.txt"


def test_a_dropped_connection_leaves_the_run_going_and_the_reconnect_gets_all_of_it(tmp_path):
    from src import agent_runs as AR

    with running_workstation(tmp_path, with_screen=False) as ws:
        async def go():
            client, acct, path = await _setup(ws)
            gate, finish = asyncio.Event(), asyncio.Event()
            run = AR.start("s-code", _workstation_run(client, acct, path, gate, finish))

            first = AR.subscribe("s-code", run)
            seen = [await first.__anext__(), await first.__anext__()]
            # The network goes: the stream is closed while it waits for the next event.
            pending = asyncio.ensure_future(first.__anext__())
            await asyncio.sleep(0.02)
            pending.cancel()
            try:
                await pending
            except (asyncio.CancelledError, StopAsyncIteration):
                pass
            await first.aclose()
            assert not run.subscribers, "nobody is connected"
            gate.set()

            for _ in range(500):
                if len(run.buffer) == 8:
                    break
                await asyncio.sleep(0.01)
            assert len(run.buffer) == 8 and run.status == "running", \
                "the run went on with nobody watching"
            got = await client.read(acct, path)
            assert got["data"] == b"written while nobody watched\n", "its work landed"

            # The page reconnects, as the resume route does: the run in flight.
            live = AR.get_active_run("s-code")
            assert live is run
            back = AR.subscribe("s-code", live)
            again = [await back.__anext__() for _ in range(8)]
            finish.set()
            again += [ev async for ev in back]
            assert again == [_ev(n) for n in range(8)] + ["data: [DONE]\n\n"], \
                "the reconnect replays every event once, in order, from the first"
            assert again[:2] == seen
            assert run.status == "done"

        asyncio.run(go())


def test_a_reconnect_mid_run_gets_the_past_then_the_rest_with_no_gap():
    from src import agent_runs as AR

    async def go():
        go_on = asyncio.Event()

        async def slow():
            for n in range(4):
                yield _ev(n)
            await go_on.wait()
            for n in range(4, 9):
                yield _ev(n)
                await asyncio.sleep(0)
            yield "data: [DONE]\n\n"

        run = AR.start("s-mid", slow())
        await asyncio.sleep(0.02)
        assert len(run.buffer) == 4 and run.status == "running"
        back = AR.subscribe("s-mid", run)
        got = [await back.__anext__() for _ in range(4)]
        go_on.set()
        got += [ev async for ev in back]
        assert got == [_ev(n) for n in range(9)] + ["data: [DONE]\n\n"]

    asyncio.run(go())


def test_a_reconnect_after_the_run_ended_finds_none_in_flight():
    from src import agent_runs as AR

    async def go():
        async def quick():
            yield _ev(0)
            yield "data: [DONE]\n\n"

        run = AR.start("s-over", quick())
        await asyncio.wait_for(run.task, 5)
        assert run.status == "done"
        assert AR.get_active_run("s-over") is None, \
            "the resume route answers 404 and the page loads the saved reply"

    asyncio.run(go())
