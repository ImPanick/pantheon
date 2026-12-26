# SPDX-License-Identifier: AGPL-3.0-or-later
"""A console shows whatever is at its end. However long, blank or fast that is,
reading it takes about as long as it is (`console_words`, `console_trials`), and
what nobody reads yet waits at the far end, not in this process (`console_wire`)."""
import asyncio
import contextlib
import time

import pytest

from src import console_trials as T
from src import console_words as CW


@pytest.mark.parametrize("answer", ["\n" * 60_000, "serial number" + "\n" * 60_000 + "%", "version" + " " * 60_000 + "%"])
def test_who_a_device_is_is_read_in_a_moment(answer):
    began = time.perf_counter()
    assert not CW.facts("show", {"show version": answer}).get("serial")
    assert time.perf_counter() - began < 2


def test_facts_read_as_they_did_through_blank_lines_and_wide_columns():
    said = "\n\nModel number      :\t EX-48  B\n\n   Software image version :   4.2.1\nSystem serial number:\n\n   ABC12345\n"
    assert CW.facts("show", {"show version": said}) == {"serial": "ABC12345", "model": "EX-48 B", "version": "4.2.1"}


def test_two_long_configurations_are_compared_in_a_moment():
    one, two = ([f"{word} {n}" for n in range(12_000)] for word in ("neighbor", "network"))
    began = time.perf_counter()
    assert "and 23994 more" in T.differs(one, two)
    assert time.perf_counter() - began < 1


def test_what_nobody_reads_waits_at_the_far_end():
    from src import console_wire as W

    async def go():
        sent = 0

        async def pours(reader, writer):
            nonlocal sent
            with contextlib.suppress(ConnectionError):
                while True:
                    writer.write(b"x" * 65536)
                    await writer.drain()
                    sent += 65536
        server = await asyncio.start_server(pours, "127.0.0.1", 0)
        wire = await W.ClearWire.open(name="x", address="127.0.0.1", port=server.sockets[0].getsockname()[1])
        try:
            before = -1
            while sent != before:           # until it can send no more
                before = sent
                await asyncio.sleep(0.3)
                assert wire._waiting <= W.WAITING_MAX + 65536
            assert len(await wire.read(1)) >= W.WAITING_MAX
            while sent == before:           # how much the system itself keeps on the way differs
                assert await wire.read(1), "it goes on once somebody reads"
        finally:
            await wire.close()
            server.close()
    asyncio.run(asyncio.wait_for(go(), 30))
