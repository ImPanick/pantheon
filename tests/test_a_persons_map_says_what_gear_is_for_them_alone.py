# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2789`. A call that goes to the gear a zone's edge is on is a plan's to make.
Which things are that gear is said by the maps of who keeps the zones: an admin's,
and, in a person's own runs, their own. What someone else draws on their map holds
up nobody (`zones.gear`)."""
from types import SimpleNamespace

import pytest

from src import infra as I
from src import oob
from src import zones as Z
from test_a_person_maps_their_infrastructure import _run, world  # noqa: F401
from test_zones_are_drawn_and_kept import drawn  # noqa: F401


@pytest.fixture()
def people(drawn, monkeypatch):  # noqa: F811
    db, _ = drawn
    I.add(db, "bob", {"name": "Bob's router", "address": "code.example.org", "kind": "router"})
    who = {"now": "ada"}
    monkeypatch.setattr("src.tool_execution.get_tool_person", lambda: who["now"])
    users = {"ada": {"is_admin": True}, "bob": {}, "cat": {}}
    import src.auth_manager_access as AM
    monkeypatch.setattr(AM, "shared_auth_manager", lambda: SimpleNamespace(users=users))
    Z._gear_cache.clear()
    yield who, users
    Z._gear_cache.clear()


def _call(url):
    return oob.call_refusal("web_fetch", '{"url": "%s"}' % url)


@pytest.mark.parametrize("person,admins_edge,bobs", [("ada", True, False), ("cat", True, False), (None, True, False), ("bob", True, True)])
def test_each_run_is_held_to_the_gear_of_who_keeps_its_zones(people, person, admins_edge, bobs):
    who, _ = people
    who["now"] = person
    assert bool(_call("https://10.1.0.1/api")) is admins_edge
    assert bool(_call("https://code.example.org/x")) is bobs


def test_where_nobody_can_be_told_apart_every_map_counts(people):
    _, users = people
    users.clear()
    assert _call("https://10.1.0.1/api") and _call("https://code.example.org/x")


def test_a_persons_own_zones_hold_for_their_calls_and_no_one_elses(world, monkeypatch):  # noqa: F811
    from src.agent_tools import ToolBlock
    from src.tool_execution import NO_TOOL_SECURITY_CONTEXT, execute_tool_block
    import src.auth_manager_access as AM
    import src.tool_execution as TE
    monkeypatch.setattr(AM, "shared_auth_manager", lambda: SimpleNamespace(users={"ada": {"is_admin": True}, "bob": {}}))
    Z._gear_cache.clear()
    Z.add("bob", {"name": "Bench", "range": "10.5.0.0/24"}, admin=False)
    db = world()
    I.add(db, "bob", {"name": "Bob's router", "address": "10.6.0.1", "kind": "router"})
    db.close()

    def call(owner, url):
        got = _run(execute_tool_block(ToolBlock("web_fetch", url), session_id="s", owner=owner,
                                      security_context=NO_TOOL_SECURITY_CONTEXT))[1]
        return got["error"] if got.get("policy") == "out_of_band" else ""
    monkeypatch.setattr(TE, "_held_by_labels", lambda tool: None)
    assert "“Bench”" in call("bob", "http://10.5.0.9/") and "“Bob's router”" in call("bob", "http://10.6.0.1/")
    monkeypatch.setattr(oob, "call_refusal", lambda *a, real=oob.call_refusal: real(*a) or "nothing said no")
    assert call("ada", "http://10.5.0.9/") == call("ada", "http://10.6.0.1/") == "nothing said no"
