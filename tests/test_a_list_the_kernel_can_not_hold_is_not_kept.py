# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2791`. What the networks closed to Apollo hold is refused in the kernel to every
command in a workstation, and nothing runs there until it is. So a list longer than
it takes is refused when it is saved, with what to do, and never found out by
everybody's next command (`networks.validate_networks`)."""
import pytest

from src import networks as N
from src import person_networks as PN
from test_a_person_maps_their_infrastructure import world  # noqa: F401


def _zone(n, **over):
    return {"name": "Shop floor", "apart": True, "cidrs": [], "hosts": [f"10.4.{i // 200}.{i % 200 + 1}" for i in range(n)], **over}


@pytest.mark.parametrize("nets,fine", [
    ([_zone(256)], True), ([_zone(257)], False), ([_zone(200), _zone(57, name="Lab")], False), ([_zone(300, apollo=True)], True),
    ([_zone(300, apart=False)], True), ([_zone(300, enabled=False)], True),
    ([_zone(256), {"name": "mgmt", "cidrs": ["10.9.0.0/24"], "hosts": [], "trust": "out-of-band"}], False)])
def test_a_list_too_long_is_said_when_it_is_saved(nets, fine, monkeypatch):
    said = N.validate_networks(nets)
    assert (said == []) is fine, said
    monkeypatch.setattr(N, "_raw_networks", lambda: nets)
    if fine:
        N.closed_ranges()
    else:
        assert "in place of its addresses" in said[0]


def test_a_persons_own_is_not_the_kernels(world):  # noqa: F811
    db = world()
    assert PN.validate(db, "bob", [_zone(300)]) == []
    db.close()
