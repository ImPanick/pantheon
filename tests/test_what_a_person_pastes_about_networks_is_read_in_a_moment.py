# SPDX-License-Identifier: AGPL-3.0-or-later
"""Words about networks, and sums over them, take a moment whatever is in them, and a
person's own networks are read beside the event loop."""
from __future__ import annotations

import asyncio
import threading
import time

import pytest

from src import addressing as A
from src import networks as N
from src.tool_index import asks_about_gear


@pytest.mark.parametrize("piece", ["0:", "de:ad:be:ef:", "1.", "a:b:c:d:e:f:1:2:3 "])
def test_a_long_paste_is_read_in_a_moment(piece):
    began = time.perf_counter()
    assert asks_about_gear(piece * (200_000 // len(piece))) is False
    assert time.perf_counter() - began < 1


def test_a_range_of_either_kind_is_still_one():
    assert all(asks_about_gear(t) for t in ("split 2001:db8:0:0::/56", "2001:db8:1:2:3:4:5:6/128", "what is 10.0.0.7", "fd00:1:2::/48 please"))


@pytest.mark.parametrize("ask", [{"sizes": ["9" * 9000]}, {"sizes": {"office": "1" * 5000}}, {"parts": "8" * 9000}, {"sizes": [10 ** 40]}])
def test_a_size_no_network_holds_is_answered_in_words(ask):
    for net in ("10.0.0.0/8", "2001:db8::/32"):
        with pytest.raises(A.AddressRefused) as no:
            A.plan(net, **ask)
        assert len(str(no.value)) < 300


def test_the_largest_ranges_there_are_take_a_moment():
    began = time.perf_counter()
    for net in ("0.0.0.0/0", "::/0"):
        assert A.plan(net) and A.plan(net, parts=64)
        assert len(A.free(A.network(net), [A.network(net)[n] for n in range(2000)])) == 5
    A.plan("0.0.0.0/0", sizes=[1] * 64)
    assert time.perf_counter() - began < 1


def test_a_persons_networks_are_not_read_on_the_event_loop(monkeypatch):
    read_on = []

    def person(owner=None):
        read_on.append(threading.current_thread() is threading.main_thread())
        return []
    monkeypatch.setattr(N, "_person_raw", person)
    monkeypatch.setattr(N, "_raw_networks", lambda: [])
    said = asyncio.run(A.about("10.0.0.0/24", [], owner="ada", admin=False))
    assert "Nothing is known" in said and read_on and not any(read_on)
