# SPDX-License-Identifier: AGPL-3.0-or-later
"""In a boot loader one line can erase the device, so Pantheon types nothing there:
not the line a person set up to be typed first, such as the one that picks a port
on a console server, either (`consoles.Session.begin`)."""
import pytest

from console_bench import bench, run, world  # noqa: F401
from src import consoles as C


def test_the_line_typed_first_is_not_typed_in_one(bench):  # noqa: F811
    bench.set_up("Switch", first="connect port 3")
    bench.set("Switch", start="loader")
    with pytest.raises(C.ConsoleRefused, match="boot loader"):
        run(C.try_it("ada", bench.ids["Switch"]))
    assert bench.entered("Switch") == []
