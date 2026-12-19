# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P38 fault tests (`B2600`): the workstation is cut while the Code
editor writes to it, and nothing typed is lost.

The owner, 2026-12-11, choosing robustness first: "most robust" has to be
provable, and losing unsaved work is the one failure that costs trust. P37 kept
unsaved text through a restart (`src/code_hot_exit.py`); these tests cut the
workstation at the worst moment instead, while the text is on its way to the
file, and then bring it back.

Driven, not read (`Law 20`): the real daemon (`tests/helpers/workstation_daemon.py`)
on a real port, the real `WorkstationClient`, and the real live documents
(`src/code_live.py`). The cut is the daemon stopping between Pantheon deciding
to write and the bytes arriving, so the write meets a closed port, as it would
when the workstation's machine restarts or its network goes. It comes back on
the same port with the same homes, as a restarted workstation does.

What is pinned, each a way to lose work if it breaks:
  * a save cut mid-write says it failed, keeps the text as unsaved, keeps the
    file as it was (never half-written), and lands once the workstation is back;
  * closing the tab while the write is cut keeps the text for hot exit, even
    when it was typed a moment before (before the usual keep delay ran), and
    it comes back when the file is next opened;
  * autosave cut mid-write keeps the text and writes it at the next save.
"""
from __future__ import annotations

import asyncio
import socket
from contextlib import ExitStack
from pathlib import Path

import pytest

from tests.helpers.workstation_daemon import running_workstation


@pytest.fixture(autouse=True)
def _fresh(tmp_path, monkeypatch):
    from src import code_hot_exit as HX
    from src import code_live as LV
    LV._reset_for_tests()
    HX._reset_for_tests(str(tmp_path / "kept"))
    # The real delays, shortened: the keep delay stays longer than the gap
    # between the last key and the cut, which is the window this file is about.
    monkeypatch.setattr(HX, "KEEP_DELAY_S", 0.5)
    monkeypatch.setattr(LV, "FLUSH_DELAY_S", 0.05)
    yield
    LV._reset_for_tests()


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class _Station:
    """The workstation, which this test can cut and bring back on its port."""

    def __init__(self, tmp_path: Path):
        self.tmp = tmp_path
        self.port = _free_port()
        self.stack = ExitStack()
        self.ws = None
        self.up()

    def up(self):
        self.ws = self.stack.enter_context(
            running_workstation(self.tmp, port=self.port, with_screen=False))

    def cut(self):
        self.ws.server.shutdown()
        self.ws.server.server_close()

    def close(self):
        self.stack.close()


class _CutOnWrite:
    """The real client, except that its next write cuts the workstation first:
    the write leaves Pantheon and meets a closed port."""

    def __init__(self, client, station: _Station):
        self._client = client
        self._station = station
        self.armed = False

    def __getattr__(self, name):
        return getattr(self._client, name)

    async def write(self, *a, **k):
        if self.armed:
            self.armed = False
            await asyncio.to_thread(self._station.cut)
        return await self._client.write(*a, **k)


@pytest.fixture
def station(tmp_path):
    s = _Station(tmp_path)
    yield s
    s.close()


def _type(cid, at, text, length):
    return [{"clientID": cid, "changes": [at, [0, text], length - at]}]


async def _setup(station, body="x = 1\n"):
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_client import WorkstationClient, account_for
    client = WorkstationClient(station.ws.url, station.ws.token)
    acct = account_for("ann")
    await client.ensure(acct)
    home = await _home_path(client, acct)
    path = f"{home}/projects/demo/a.py"
    await client.write(acct, path, body.encode(), make_dirs=True)
    return _CutOnWrite(client, station), acct, path


async def _file(station, acct, path) -> bytes:
    from src.workstation_client import WorkstationClient
    got = await WorkstationClient(station.ws.url, station.ws.token).read(acct, path)
    return got["data"]


async def _settle(seconds=1.2):
    await asyncio.sleep(seconds)


def _kept():
    from src import code_hot_exit as HX
    return HX.store_files()


def test_a_save_cut_mid_write_keeps_the_text_and_lands_when_the_workstation_is_back(station):
    from src import code_live as LV
    from src.workstation_client import WorkstationError

    async def go():
        client, acct, path = await _setup(station)
        await LV.join(client, acct, path, user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push(acct, path, user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0  # typed before the cut", 6), autosave=False)
        client.armed = True
        with pytest.raises(WorkstationError):
            await LV.save(acct, path, user="ann", client_id="ea")
        doc = LV.doc_for(acct, path)
        assert doc is not None and doc.unsaved(), "a failed save says the text is still unsaved"
        assert doc.text == "x = 10  # typed before the cut\n"
        await _settle()
        assert len(_kept()) == 1, "the unsaved text is kept for hot exit while the save can't land"

        await asyncio.to_thread(station.up)
        assert await _file(station, acct, path) == b"x = 1\n", \
            "the file is as it was, not half-written"
        got = await LV.save(acct, path, user="ann", client_id="ea")
        assert got["unsaved"] is False
        assert await _file(station, acct, path) == b"x = 10  # typed before the cut\n"
        assert _kept() == [], "once the file holds it, the copy goes"

    asyncio.run(go())


def test_closing_the_tab_while_the_write_is_cut_keeps_what_was_just_typed(station):
    """The window the keep delay leaves: the last key, then the tab closed at
    once, and the write that closing makes is the one that is cut. The text
    was typed less than `KEEP_DELAY_S` ago, so no copy was kept yet."""
    from src import code_live as LV
    from src.workstation_client import WorkstationError

    async def go():
        client, acct, path = await _setup(station)
        await LV.join(client, acct, path, user="ann", name="ann", client_id="ea", autosave=False)
        await LV.push(acct, path, user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0  # the last thing typed", 6), autosave=False)
        assert _kept() == [], "the keep delay has not run yet"
        client.armed = True
        with pytest.raises(WorkstationError):
            await LV.leave(acct, path, user="ann", client_id="ea", save=True)
        await _settle()
        assert len(_kept()) == 1, "the text that could not be written is kept"

        LV._docs.clear()   # Pantheon restarted meanwhile, for good measure
        await asyncio.to_thread(station.up)
        assert await _file(station, acct, path) == b"x = 1\n"
        got = await LV.join(client._client, acct, path, user="ann", name="ann",
                            client_id="eb", autosave=False)
        assert got["text"] == "x = 10  # the last thing typed\n"
        assert got["unsaved"] is True and got["restored"]["at"] > 0

    asyncio.run(go())


def test_an_autosave_cut_mid_write_keeps_the_text_for_the_next_save(station):
    from src import code_live as LV

    async def go():
        client, acct, path = await _setup(station)
        await LV.join(client, acct, path, user="ann", name="ann", client_id="ea", autosave=True)
        client.armed = True
        await LV.push(acct, path, user="ann", client_id="ea", version=0,
                      updates=_type("ea", 5, "0  # autosaved into a cut", 6), autosave=True)
        await _settle()
        doc = LV.doc_for(acct, path)
        assert doc is not None and doc.unsaved()
        assert len(_kept()) == 1, "an autosave that could not land leaves the text kept"

        await asyncio.to_thread(station.up)
        await LV.save(acct, path, user="ann", client_id="ea")
        assert await _file(station, acct, path) == b"x = 10  # autosaved into a cut\n"
        assert _kept() == []

    asyncio.run(go())
