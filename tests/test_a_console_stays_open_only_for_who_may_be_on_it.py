# SPDX-License-Identifier: AGPL-3.0-or-later
"""A console a person has open is theirs while they may use consoles, and what
answered on one is kept for the way it was asked over (`src/consoles.py`)."""
import asyncio
import contextlib
import json

import pytest

from console_bench import bench, run, world  # noqa: F401
from src import consoles as C


def _facts(bench):  # noqa: F811
    from core.database import InfraConsole
    bench.db.expire_all()
    row = bench.db.query(InfraConsole).filter(InfraConsole.entry_id == bench.ids["Switch"]).one()
    return json.loads(row.facts), row.tested_at


def test_a_console_set_up_anew_while_it_was_tried_keeps_nothing_of_the_old_one(bench, monkeypatch):  # noqa: F811
    bench.set_up("Switch")
    real = C.session

    @contextlib.asynccontextmanager
    async def slow(*a, **kw):
        async with real(*a, **kw) as s:
            yield s
        bench.set_up("Switch", port=bench.ports["Spare"])
    monkeypatch.setattr(C, "session", slow)
    with pytest.raises(C.ConsoleRefused, match="set up anew"):
        run(C.try_it("ada", bench.ids["Switch"]))
    assert _facts(bench) == ({}, None)
    monkeypatch.setattr(C, "session", real)
    assert run(C.try_it("ada", bench.ids["Switch"]))["facts"]["serial"] == "SPARE999"


@pytest.mark.parametrize("how", ["no admin any more", "consoles off", "stopped"])
def test_it_closes_when_they_may_not_be_on_it_any_more(bench, monkeypatch, how):  # noqa: F811
    bench.set_up("Switch")

    async def go():
        await C.person_open("ada", bench.ids["Switch"])
        assert C.on_now()
        if how == "stopped":
            bench.settings["consoles_stopped"] = True
        elif how == "consoles off":
            bench.settings["consoles_enabled"] = False
        else:
            monkeypatch.setattr("src.agent_tools.hosts_tools._admin", lambda owner: False)
        for _ in range(80):
            if not C.on_now() and not C._open:
                return
            await asyncio.sleep(0.1)
        raise AssertionError("it is still open")
    run(go())
