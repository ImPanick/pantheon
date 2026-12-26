# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2761` — a goal the person asked for in the VM is worked on the VM's screen.

The owner, 2026-12-25: *"if the user requests the Agent to use the VM instead
of any CLI... the LLM should do so"*. Apollo hands a goal to a lead in its own
words, the lead hands parts on in its own, and a scheduled job runs with nobody
there, so the ask had three places to go missing. The goal suite's world: the
real scheduler, loop, gate and tools, a scripted model, a recording VM."""
from __future__ import annotations

import json

import pytest

from core.database import ApolloTask
from src import vm_request as vmr
from src.apollo import fleet as F
from src.apollo import tasks as T
from src.apollo import tool as AT
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.apollo_world import OWNER, bash, fleet, goal_world, plan, report  # noqa: F401


def screen(action, **args):
    return "```computer\n" + json.dumps({"action": action, **args}) + "\n```"


@pytest.fixture(autouse=True)
def a_screen_that_answers(monkeypatch):
    import src.agent_loop as al
    from src import tool_result_images
    monkeypatch.setattr(al, "_computer_unavailable_reason", lambda owner, **k: None)
    monkeypatch.setattr(tool_result_images, "sees_images", lambda model, url: True)


GOAL = "Use the VM to set up nginx on the web server"


@pytest.mark.asyncio
async def test_the_lead_works_the_screen_and_its_shell_is_refused(goal_world):  # noqa: F811
    w = goal_world
    w.says("Ops lead", [plan("Open a terminal in the VM", "Install nginx"),
                         bash("ssh web sudo apt-get install -y nginx"),
                         screen("screenshot"), screen("type", text="sudo apt-get install -y nginx"),
                         plan("Open a terminal in the VM", "Install nginx", done=2),
                         report("nginx is installed; the last screenshot shows it active.")])
    tid = await w.go(GOAL)
    goal = await w.task(tid)
    assert goal["state"] == "done", (goal["question"], goal["ask_words"], goal["next_step"], w.ran, [h["said"][:60] for h in w.heard])
    assert goal["in_vm"] is True, "its page has nothing to offer the watch button by"
    assert w.commands() == [], "it went through the shell"
    assert [t for t, _c in w.ran] == ["computer", "computer"]
    told = w.told("Ops lead")
    assert "asked for this goal to be done in the VM" in told and "power_on" in told
    assert "a real Linux computer" not in told, "told to use the shell in the same breath"


@pytest.mark.asyncio
async def test_a_goal_nobody_asked_to_see_keeps_its_shell(goal_world):  # noqa: F811
    w = goal_world
    w.says("Ops lead", [plan("Check the disk"), bash("df -h /"), plan("Check the disk", done=1),
                         report("The disk is 40% full.")])
    goal = await w.task(await w.go("Check the disk on the web server"))
    assert goal["state"] == "done", (goal["question"], goal["next_step"], w.ran, await w.cards(), [h["said"][:60] for h in w.heard])
    assert goal["in_vm"] is False
    assert w.commands() == ["df -h /"]


@pytest.mark.asyncio
async def test_a_teammate_inherits_the_ask(goal_world):  # noqa: F811
    w = goal_world
    hand = {"name": "Installer", "role": "Installs packages", "steps": ["Install"], "tools": ["bash", "computer"]}
    w.says("Ops lead", [plan("Hand it on"), fleet("delegate", lead=hand, brief="Install nginx on web."),
                         report("Handed on.")],
           [plan("Hand it on", done=1), report("nginx is installed.")])
    w.says("Installer", [plan("Install"), bash("apt-get install nginx"), screen("screenshot"),
                         plan("Install", done=1), report("Installed, as the last screenshot shows.")])
    tid = await w.go(GOAL)
    mate = (await w.team(tid))["members"][1]
    assert mate["state"] == "done", mate
    kept = await w.task(mate["id"])
    assert vmr.brief_asks(kept["brief"]) and kept["in_vm"], kept
    assert w.commands() == [] and [t for t, _c in w.ran] == ["computer"]


def test_apollo_keeps_the_ask_in_a_goal_it_words_itself(apollo_db, monkeypatch):  # noqa: F811
    monkeypatch.setattr("src.apollo.tool.SessionLocal", apollo_db, raising=False)
    monkeypatch.setattr("core.database.SessionLocal", apollo_db)
    asked = []
    monkeypatch.setattr(vmr, "asked_in_chat",
                        lambda sid, owner, just_now=False: asked.append((sid, owner, just_now)) or sid == "vm-chat")
    AT.run_sync(OWNER, {"action": "create_task", "title": "Set up nginx", "brief": "On web, with TLS."}, "vm-chat")
    AT.run_sync(OWNER, {"action": "create_task", "title": "Read the news", "brief": "Three lines."}, "other-chat")
    db = apollo_db()
    try:
        got = {t.title: t.brief for t in db.query(ApolloTask).all()}
    finally:
        db.close()
    assert vmr.BRIEF_LINE in got["Set up nginx"] and got["Set up nginx"].startswith("On web, with TLS.")
    assert got["Read the news"] == "Three lines."
    assert asked == [("vm-chat", OWNER, False), ("other-chat", OWNER, False)]


def test_a_long_hand_off_keeps_the_ask_within_the_brief(apollo_db):  # noqa: F811
    db = apollo_db()
    try:
        goal = T.create(db, OWNER, title=GOAL, started_by="person")
        goal.lead_agent = "goal-lead"
        child = F.hand_off(db, OWNER, goal, from_agent="goal-lead", to_agent=None, brief="x" * (T.BRIEF_MAX * 2),
                           lead={"name": "Hand", "role": "Does it.", "tools": ["computer"]})
        assert len(child.brief) <= T.BRIEF_MAX and vmr.brief_asks(child.brief)
    finally:
        db.close()
