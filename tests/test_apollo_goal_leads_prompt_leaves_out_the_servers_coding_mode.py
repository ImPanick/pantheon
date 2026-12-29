# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal's lead on the workstation is not sent the server's coding mode.

The owner's test on Cybertooth (2026-12-04): qwen3.8-27b spent about two and a
half minutes reading a goal lead's prompt before its first token. Measured on
a goal's first call in the goal suite's world (`tests/helpers/apollo_world.py`),
on an endpoint that has not said whether it takes native tools: a system
prompt of 14,102 characters and 11 tool schemas, about 7,000 tokens. 1,617 of
those characters were *Workspace coding mode*: it names the server's project
folder as where to work, and `get_workspace` and `apply_patch`, which a lead
isn't offered, while the lead's own brief says its shell and files are the
person's workstation and not Pantheon's server.

A goal's run whose tools go to the workstation leaves that block out. A goal
with no workstation, and every other run, keep it.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from src.model_context import estimate_tokens
from tests.helpers.apollo_world import goal_world, plan, report  # noqa: F401

VM = "Update the workstation with apt and install Docker"
CODING = "## Workspace coding mode"


def _first_call(w, name):
    for h in w.heard:
        if h["who"] == name and h["run"] == 0 and h["turn"] == 0:
            return h["messages"]
    raise AssertionError(f"{name} never ran")


def _system(messages):
    return "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")


class _LongestDay(datetime):
    """The prompt names today and tomorrow, so its length follows the calendar.
    Measured on the day whose words are longest: a Wednesday in September."""

    @classmethod
    def now(cls, tz=None):
        at = datetime(2026, 9, 23, 22, 30, tzinfo=timezone.utc)
        return at.astimezone(tz) if tz else at.replace(tzinfo=None)


@pytest.mark.asyncio
async def test_a_lead_on_the_workstation_is_not_told_to_work_in_the_servers_folder(goal_world, monkeypatch):
    monkeypatch.setattr("src.user_time.datetime", _LongestDay)
    w = goal_world
    w.says("Ops lead", [plan("Update apt", done=1), report("Updated.")])
    await w.go(VM)
    sent = _first_call(w, "Ops lead")
    system = _system(sent)
    assert CODING not in system and "get_workspace" not in system
    assert "alice's own workstation" in system, "the lead's own brief still says where it works"
    # Measured: 4,784 tokens of messages before, by this estimate, and the
    # block alone was about 540 of them.
    # `git` joined the lead's kit (2026-12-07, the owner's ask): about 280 more.
    # How a reply is drawn (`src/chat_formatting.py`, 2026-12-08, the owner's
    # ask for every model): about 220 more, 4,846 measured; with callouts,
    # footnotes and file names in it (the same day), about 30 more.
    # Charts, diagram kinds, folded callouts and <kbd> (2026-12-09, the
    # owner's "graphs as well"): about 100 more, 4,984 measured.
    # A lead researching for itself (`DR-4`, 2026-12-10, the owner's ask):
    # about 80 more, 5,064 measured.
    # A report that opens with what isn't done, and a search that names its
    # subject in full (2026-12-27, PR 350): 20 more, 5,131 on the longest day.
    assert estimate_tokens(sent) < 5_150, estimate_tokens(sent)


@pytest.mark.asyncio
async def test_a_goal_with_no_workstation_keeps_the_coding_mode(goal_world):
    w = goal_world
    w.workstation_on = False
    w.says("Ops lead", [plan("Update apt", done=1), report("Updated.")])
    await w.go(VM)
    assert CODING in _system(_first_call(w, "Ops lead"))


def test_the_prompt_keeps_the_block_unless_told_not_to():
    from src.agent_loop import _build_system_prompt
    messages = [{"role": "user", "content": "Fix the failing test in this repo"}]
    kept, _ = _build_system_prompt(list(messages), "m", None, None, relevant_tools={"read_file"},
                                   workspace="/srv/projects/p")
    left, _ = _build_system_prompt(list(messages), "m", None, None, relevant_tools={"read_file"},
                                   workspace="/srv/projects/p", workspace_rules=False)
    assert CODING in _system(kept) and CODING not in _system(left)
