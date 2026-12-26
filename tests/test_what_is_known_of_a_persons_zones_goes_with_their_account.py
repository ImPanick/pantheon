# SPDX-License-Identifier: AGPL-3.0-or-later
"""What Pantheon knows of the network under a person's zones (`src/zones.py`,
`infra_zones`) is that person's: it goes when they are erased, moves with a new
name, and holds the old name while it is there. The install's own stays."""
import json

from src import account_data
from src import zones as Z
from test_a_person_maps_their_infrastructure import world  # noqa: F401

FOUND = {"by": "bob", "at": "2026-12-01T00:00:00Z", "tried": [{"a": "Lab", "b": "Desk", "from": "x", "to": "y", "port": 22, "state": "held"}]}


def _kept(factory):
    from core.database import InfraZones
    db = factory()
    try:
        for key in (account_data._account_keys(["bob"])[-1], ""):
            Z._keep_state(db, key, done={"Lab": {"range": ["10.1.0.0/24"]}}, found=FOUND)
        return lambda: {r.account: json.loads(r.found)["by"] for r in factory().query(InfraZones).all()}
    finally:
        db.close()


def test_erasing_a_person_takes_it_and_leaves_the_installs(world):  # noqa: F811
    rows = _kept(world)
    assert len(rows()) == 2 and "infra_zones" in account_data.name_has_data("bob")
    account_data._erase_rows(["bob"])
    assert list(rows()) == [""]


def test_a_new_name_takes_it_along_and_is_who_it_is_checked_as(world):  # noqa: F811
    rows = _kept(world)
    db = world()
    account_data.rename_references(db, "bob", "robert")
    db.commit()
    db.close()
    assert rows() == {account_data._account_keys(["robert"])[-1]: "robert", "": "robert"}
    assert "infra_zones" not in account_data.name_has_data("bob")
