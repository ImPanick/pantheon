# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every call is read for an address in the out-of-band network before it runs
(`src/oob.py`). A number too long to be one is no address, and the rest is read."""
import pytest

from src import networks as N
from src import oob

NETS = [N.Network("mgmt", cidrs=["10.9.0.0/24"], trust="out-of-band")]


@pytest.mark.parametrize("long", ["1" * 5000, "1" * 5000 + ".1.1.1", "@" + "7" * 5000, "http://" + "9" * 6000 + "/x"])
def test_a_long_number_is_no_address_and_hides_none(long):
    assert oob.named_nets(long, NETS) == []
    assert oob.named_nets(f"{long} http://10.9.0.5/", NETS) == NETS


@pytest.mark.parametrize("said", ["0" * 5000 + "10.9.0.5", "http://" + "0" * 40 + "168361989/", "http://168361989/"])
def test_zeros_in_front_change_nothing(said):
    assert oob.named_nets(said, NETS) == NETS
