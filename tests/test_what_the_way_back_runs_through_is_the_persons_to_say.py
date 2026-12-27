# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2796`. A change on a console stands on the way there that the map shows, so once
a console is set up a model joins nothing on the map to anything else by itself: a new
thing that would lie between two others waits for the person's yes, as a new line does
(`infra_words.put`)."""
import json

import pytest

from src import infra as I
from test_a_person_maps_their_infrastructure import _say, _tool, world  # noqa: F401

SAID = "The patch panel is new. Can Pantheon box still get to the console server past the core switch?"


@pytest.fixture()
def told(world):  # noqa: F811
    db = world()
    ids = {n: I.add(db, "ada", {"name": n})[0] for n in ("Pantheon box", "Console server", "Core switch")}
    _say(world, SAID)

    def console():
        from core.database import InfraConsole
        db.add(InfraConsole(entry_id=ids["Core switch"], account=I.account("ada"), way=json.dumps({"way": "serial", "device": "x", "baud": 9600}),
                            family="show"))
        db.commit()
    yield db, console
    db.close()


def _ways(db):
    db.expire_all()
    e = next((e for e in I.entries(db, "ada") if e["name"] == "Patch panel"), None)
    return None if e is None else (sorted(k["name"] for k in e["links"]), e["inside_names"])


BETWEEN = [{"connects": ["Pantheon box", "Console server"]}, {"inside": "Pantheon box", "connects": ["Console server"]}]


@pytest.mark.parametrize("ways", BETWEEN)
def test_a_new_thing_between_two_others_waits_for_a_yes(told, ways):
    db, console = told
    console()
    got = _tool({"action": "add", "name": "Patch panel", **ways})
    assert got["exit_code"] == 0 and _ways(db) is None, got
    assert [c["name"] for c in I.changes(db, "ada", state="proposed")] == ["Patch panel"]


def test_one_that_hangs_on_one_thing_is_added(told):
    db, console = told
    console()
    _tool({"action": "add", "name": "Patch panel", "connects": ["Console server"]})
    assert _ways(db) == (["Console server"], [])


def test_without_a_console_it_is_as_it_was(told):
    db, _ = told
    _tool({"action": "add", "name": "Patch panel", **BETWEEN[0]})
    assert _ways(db) == (["Console server", "Pantheon box"], [])
