# SPDX-License-Identifier: AGPL-3.0-or-later
"""A way back that was rehearsed holds for a device that is, where the change
goes, as the spare was: an undo may not take away what stood there before, or put
back what never did. So where the two differ in that, the rehearsal does not pass,
and a device that changed since it did is not typed on (`src/console_trials.py`)."""
import json

import pytest

from console_bench import bench, world  # noqa: F401
from console_standin import DEFAULTS
from test_a_console_change_is_rehearsed_shown_and_taken_back import ready  # noqa: F401

VLAN = {"title": "A network for guests", "steps": [{
    "on": "Switch", "type": ["configure terminal", "vlan 10", "end"], "undo": ["configure terminal", "no vlan 10", "end"]}],
    "check": [{"on": "Switch", "say": "show vlan", "expect": "vlan 10"}]}
PORT = {"title": "Open the port", "steps": [{
    "on": "Switch", "type": ["configure terminal", "interface Ethernet2", "no shutdown", "end"],
    "undo": ["configure terminal", "interface Ethernet2", "shutdown", "end"]}],
    "check": [{"on": "Switch", "say": "show interfaces", "expect": "ok"}]}
CONFIG = DEFAULTS["config"]
HAS_IT = [*CONFIG[:-1], "vlan 10", "end"]
IS_UP = [ln for ln in CONFIG if ln.strip() != "shutdown"]


@pytest.mark.parametrize("body,config,words", [
    (VLAN, HAS_IT, "“vlan 10” is on “Switch” already"), (PORT, IS_UP, "does not hold")])
def test_a_rehearsal_does_not_pass_where_the_undo_would_change_what_was_there(ready, body, config, words):  # noqa: F811
    ready.set("Switch", config=config)
    got = ready.call("rehearse", body)
    assert got["exit_code"] == 1 and words in got["output"] and "did not pass" in got["output"], got
    assert ready.state("Spare")["config"] == CONFIG and ready.typed() == []


@pytest.mark.parametrize("body,config", [(VLAN, HAS_IT), (PORT, IS_UP)])
def test_a_device_changed_since_the_rehearsal_is_not_typed_on(ready, body, config):  # noqa: F811
    assert ready.call("rehearse", body)["exit_code"] == 0
    ready.set("Switch", config=config)
    got = ready.call("change", body)
    assert got["exit_code"] == 1 and "Nothing was typed" in str(got), got
    assert ready.typed() == [] and ready.state("Switch")["config"] == config


def test_two_steps_on_one_device_are_held_one_after_the_other(ready):  # noqa: F811
    both = {**VLAN, "steps": [*VLAN["steps"], {
        "on": "Switch", "type": ["configure terminal", "no vlan 10", "vlan 11", "end"],
        "undo": ["configure terminal", "no vlan 11", "vlan 10", "end"]}], "check": [{**VLAN["check"][0], "expect": "vlan 11"}]}
    assert ready.call("rehearse", both)["exit_code"] == 0
    got = ready.call("change", both)
    assert got["exit_code"] == 0, got
    assert "vlan 11" in ready.state("Switch")["config"] and "vlan 10" not in ready.state("Switch")["config"]


def test_a_rehearsal_kept_without_what_it_changed_is_run_again(ready):  # noqa: F811
    from core.database import InfraRehearsal
    from src import infra_plan as P
    assert ready.call("rehearse", VLAN)["exit_code"] == 0
    row = ready.db.query(InfraRehearsal).one()
    row.said = json.dumps(json.loads(row.said)["said"])
    ready.db.commit()
    assert "Rehearse it again" in P.early(json.dumps({"action": "change", **VLAN}), "ada")
