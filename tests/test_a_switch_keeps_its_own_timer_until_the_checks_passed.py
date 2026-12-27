# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2923`. The makers' timers put a change back unless somebody says to keep it. Pantheon said
so as soon as it could sign in again, before the plan's checks: a change that let Pantheon in and
broke what it was for was then kept, and only Pantheon could take it back. Now the device is told
once every check passed. Against stand-ins behind a real `sshd`; no real gear was asked."""
import asyncio
import json
import time

import pytest

from src import command_lines as L
from src import infra as I
from src import infra_plan as P
from switch_bench import rack, run, world  # noqa: F401
from test_a_switch_with_only_a_command_line_is_changed_safely import TIMED, plan

DROPS = ("eos", "ios")


@pytest.fixture()
def looks(rack, monkeypatch):  # noqa: F811
    """What the switch was at each check, and what a test does there."""
    seen, really = [], L.saw
    seen_and = {"then": None}

    async def saw(c, line, expect, **who):
        seen.append(rack.now)
        if seen_and["then"]:
            await seen_and["then"]()
        return await really(c, line, expect, **who)
    monkeypatch.setattr(L, "saw", saw)
    seen_and["seen"] = seen
    return seen_and


@pytest.mark.parametrize("kind", TIMED)
def test_the_timer_runs_while_the_checks_do_and_ends_after_them(rack, looks, kind):  # noqa: F811
    rack.be(kind).tried()
    assert "unless every check passed" in rack.card(plan(kind))["steps"][0]["note"]
    got = rack.go(plan(kind))
    assert got["ok"], got["text"]
    assert looks["seen"] and all(now["pending"] for now in looks["seen"]), "kept before anything was checked"
    assert rack.now["pending"] is None and "cameras" in json.dumps([rack.now["config"], rack.now["flat"]])


@pytest.mark.parametrize("kind", TIMED)
def test_where_pantheon_ends_during_the_checks_the_switch_goes_back_by_itself(rack, looks, monkeypatch, kind):  # noqa: F811
    rack.be(kind).tried()
    before, card = rack.now, rack.card(plan(kind))

    async def hangs():
        await asyncio.sleep(600)

    async def nothing(*a):      # a process that ended takes nothing back
        return None
    looks["then"] = hangs
    monkeypatch.setattr(P, "_called_off", nothing)

    async def go():
        task = asyncio.create_task(P.carry_out(P.parse(plan(kind)), owner="ada", seen=card["targets"], session_id="s1", paths=P.edges(card)))
        while not looks["seen"]:
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(go())
    time.sleep(5 * 5.0 + 1)
    assert "hostname core" in rack.look("show configuration | display set" if kind == "junos" else "display current-configuration" if kind == "comware" else
                                        "show running-config") or kind == "junos"
    assert (rack.now["config"], rack.now["flat"], rack.now["pending"]) == (before["config"], before["flat"], None)


@pytest.mark.parametrize("kind", TIMED)
def test_a_check_that_fails_ends_with_the_timer_and_not_with_a_kept_mistake(rack, looks, kind):  # noqa: F811
    rack.be(kind).tried()
    before, began = rack.now, time.monotonic()
    got = rack.go(plan(kind, expect="doorbells"))
    assert not got["ok"] and "What was done was put back" in got["text"], got["text"]
    assert (rack.now["config"], rack.now["flat"], rack.now["pending"]) == (before["config"], before["flat"], None)
    assert time.monotonic() - began < 25, "it goes back now, not when the timer ends"
    confirms = [ln for ln in rack.entered if "confirm" in ln or ln.endswith("commit")]
    assert not confirms or kind not in DROPS, "one that can be told to go back is never told to keep it"


def test_checks_that_take_longer_than_the_timer_are_no_pass(rack, looks):  # noqa: F811
    rack.be("ios").tried()

    async def slow():
        await asyncio.sleep(26)
    looks["then"] = slow
    got = rack.go(plan("ios", expect="1"))
    assert not got["ok"] and "did not stay on “Core switch”" in got["text"] and "longer than the device waits" in got["text"], got["text"]
    assert "vlan 30" not in rack.now["config"] and rack.now["pending"] is None


@pytest.mark.parametrize("kind", ("ios", "junos"))
def test_what_somebody_else_typed_meanwhile_is_not_taken_with_it(rack, looks, kind):  # noqa: F811
    rack.be(kind).tried()

    async def another():
        rack.set(config={**rack.now["config"], "Ethernet6": ["description printer"]})
        looks["then"] = None
    looks["then"] = another
    got = rack.go(plan(kind, expect="doorbells"))
    assert not got["ok"], got["text"]
    now = rack.now
    assert now["config"]["Ethernet6"] == ["description printer"] and "cameras" not in json.dumps([now["config"], now["flat"]]), got["text"]


def test_a_stop_during_the_checks_takes_it_back_with_the_timer_behind_it(rack, looks):  # noqa: F811
    rack.be("eos").tried()
    before, card = rack.now, rack.card(plan("eos"))

    async def hangs():
        await asyncio.sleep(600)
    looks["then"] = hangs

    async def go():
        task = asyncio.create_task(P.carry_out(P.parse(plan("eos")), owner="ada", seen=card["targets"], session_id="s1", paths=P.edges(card)))
        while not looks["seen"]:
            await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    run(go())
    assert (rack.now["config"], rack.now["pending"]) == (before["config"], None) and not [ln for ln in rack.entered if ln.endswith(" commit")]


def test_only_the_last_on_a_device_waits_and_only_with_nothing_else_after_it(rack):  # noqa: F811
    def step(name, over="cli"):
        return {"over": over, "entry": {"id": name}}
    assert P._held_open([step("a"), step("b")]) == {0, 1}
    assert P._held_open([step("a"), step("b"), step("c"), step("d")]) == {1, 2, 3}, "a fourth could outlast the first"
    assert P._held_open([step("a"), step("a")]) == {1}, "a device has one timer"
    assert P._held_open([step("a"), step("b", "")]) == set(), "what takes an hour would outlast it"
    rack.be("ios").tried()
    two = plan("ios", steps=[*plan("ios")["steps"], {"on": "Core switch", "type": ["interface Ethernet5", "description camera"],
                                                     "undo": ["interface Ethernet5", "description old"]}])
    notes = [s["note"] for s in rack.card(two)["steps"]]
    assert "every check" not in notes[0] and "every check" in notes[1]
    got = rack.go(two)
    assert got["ok"] and rack.now["config"]["Ethernet5"] == ["description camera"] and rack.now["pending"] is None, got["text"]
    assert I.entries
