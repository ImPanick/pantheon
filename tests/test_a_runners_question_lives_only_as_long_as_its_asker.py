# SPDX-License-Identifier: AGPL-3.0-or-later
"""A question for a host's runner is answered on the connection that is open,
and is gone once nobody waits for it.

A change with a timer makes the runner dial again, so for a while Pantheon
holds two connections from one host: the one that ended and the new one. The
word to keep the change goes out on the new one. A change whose plan was
stopped, or whose Pantheon was restarted, before the runner took it is
withdrawn: a runner that comes back later does not run it.

Driven: the real relay handler over real sockets and a real SQLite queue.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime as dt
import json
import threading
import time

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from src import host_runner as R
from src import hosts as H

SECRET = "the-relay-secret"


@pytest.fixture
def host(tmp_path, monkeypatch):
    import core.database as cdb
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__, cdb.HostJob.__table__,
                                                 cdb.HostRunnerLink.__table__])
    monkeypatch.setattr(cdb, "SessionLocal", sessionmaker(bind=engine, autoflush=False, autocommit=False))
    saved = H.save_host({"name": "r430", "backend": "runner", "owner": "ada"})
    H.set_options(saved["id"], {"serial": "ab"})
    return H.load(saved["id"])


class Runner:
    """The runner's end of one connection, past the TLS in front of it."""

    def __init__(self, reader, writer):
        self.reader, self.writer = reader, writer

    @classmethod
    async def dial(cls, port, host):
        me = cls(*await asyncio.open_connection("127.0.0.1", port))
        me.say({"secret": SECRET, "cn": f"runner-{host['id']}", "serial": "ab", "address": "192.0.2.1"})
        me.say({"hello": "1", "changes": True})
        assert (await me.hear())["welcome"] == host["name"]
        return me

    def say(self, value):
        self.writer.write(json.dumps(value).encode() + b"\n")

    async def hear(self, seconds=10):
        while True:
            said = json.loads(await asyncio.wait_for(self.reader.readline(), seconds))
            if "ping" not in said:
                return said
            self.say({"pong": 1})

    async def answer(self, result):
        job = (await self.hear())["job"]
        self.say({"job": job["id"], "result": result})
        return job

    def hang_up(self):
        self.writer.close()


@contextlib.asynccontextmanager
async def _listening():
    server = await asyncio.start_server(R._relay_handler(SECRET), "127.0.0.1", 0)
    try:
        yield server.sockets[0].getsockname()[1]
    finally:
        server.close()
        for task in asyncio.all_tasks() - {asyncio.current_task()}:
            task.cancel()


def _jobs():
    import core.database as cdb
    with cdb.SessionLocal() as db:
        return [(j.arg, j.status) for j in db.query(cdb.HostJob).all()]


def test_what_is_asked_after_a_runner_dialled_again_goes_to_the_new_connection(host):
    async def go():
        async with _listening() as port:
            for n in range(6):
                first = await Runner.dial(port, host)
                asked = asyncio.create_task(R.run_change(host, "@guarded {}"))
                await first.answer({"allowed": True, "exit_code": 0, "seconds": 90})
                assert (await asked)["exit_code"] == 0
                first.hang_up()
                again = await Runner.dial(port, host)
                kept = asyncio.create_task(R.run_change(host, f"@keep {n}"))
                job = await again.answer({"allowed": True, "exit_code": 0, "guard": "kept"})
                assert job["arg"] == f"@keep {n}"
                assert (await kept)["guard"] == "kept"
                await asyncio.sleep(1.2)        # the ended connection has been put away by now
                assert R.link(host["id"])["connected"] is True
                again.hang_up()
    asyncio.run(asyncio.wait_for(go(), 60))


def test_a_connection_that_ended_does_not_say_the_new_one_is_gone(host, monkeypatch):
    ending, mark = threading.Event(), R._mark

    def slow(host_id, connected, about=None):
        if not connected:
            ending.set()
            time.sleep(0.5)             # the end of the old one is still being written
        mark(host_id, connected, about)
    monkeypatch.setattr(R, "_mark", slow)

    async def go():
        async with _listening() as port:
            (await Runner.dial(port, host)).hang_up()
            assert await asyncio.to_thread(ending.wait, 10)
            again = await Runner.dial(port, host)
            await asyncio.sleep(0.8)
            assert R.link(host["id"])["connected"] is True
            again.hang_up()
    asyncio.run(go())


def test_a_connection_that_ends_before_its_answer_says_so_at_once(host):
    async def go():
        async with _listening() as port:
            runner = await Runner.dial(port, host)
            asked = asyncio.create_task(R.run_change(host, "systemctl restart web"))
            await runner.hear()
            runner.hang_up()
            got = await asyncio.wait_for(asked, 10)
            assert got["exit_code"] != 0 and "ended" in got["error"]
            from src.hosts import _lost
            assert _lost(got), "whether it ran there is not known, and is not said to be"
    asyncio.run(go())


def test_a_change_nobody_waits_for_is_not_run_when_the_runner_comes_back(host):
    async def go():
        async with _listening() as port:
            await asyncio.to_thread(R._mark, host["id"], True)      # heard from a moment ago, and gone since
            asked = asyncio.create_task(R.run_change(host, "systemctl stop web"))
            while not _jobs():
                await asyncio.sleep(0.05)
            asked.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asked
            runner = await Runner.dial(port, host)
            with pytest.raises(asyncio.TimeoutError):
                await runner.hear(seconds=2)
    asyncio.run(go())


def test_a_change_left_by_a_pantheon_that_stopped_is_not_run_later(host):
    import core.database as cdb
    job = R._queue(host["id"], "", "systemctl stop web", "change")
    assert R._claim(host["id"])["id"] == job
    job = R._queue(host["id"], "", "systemctl stop web", "change")
    with cdb.SessionLocal() as db:
        db.query(cdb.HostJob).filter(cdb.HostJob.id == job).update(
            {"created_at": R._naive_now() - dt.timedelta(seconds=R.CHANGE_SECONDS + 5)})
        db.commit()
    assert R._claim(host["id"]) is None


def test_a_question_about_a_job_leaves_nothing_behind(host):
    """`B3060`. A job of ten hours is asked after thousands of times, each answer with all it said."""
    async def go():
        async with _listening() as port:
            runner = await Runner.dial(port, host)
            asked = asyncio.create_task(R.run_change(host, "@ended " + "a" * 32))
            job = (await runner.hear())["job"]
            runner.say({"job": job["id"], "result": {"allowed": True, "exit_code": 0, "output": "token=abc", "long": "running"}})
            assert (await asyncio.wait_for(asked, 10))["long"] == "running"
            assert _jobs() == []
    asyncio.run(go())
