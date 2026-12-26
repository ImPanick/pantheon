# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plan that runs says so while it does, also in the middle of a long step, so
another copy of Pantheon on the same database neither shows it as cut off nor puts
it back under it (`infra_plan._said_to_run`)."""
import asyncio
import json
from datetime import timedelta

from src import hosts as H
from src import infra_plan as P
from src.background_tasks import BACKGROUND_TASKS
from test_a_person_maps_their_infrastructure import _run, world  # noqa: F401
from test_zones_are_drawn_and_kept import drawn  # noqa: F401


def test_nothing_goes_on_saying_so_once_the_plan_is_done():
    async def one():
        before = set(BACKGROUND_TASKS)
        async with P._said_to_run("a-plan"):
            assert len(BACKGROUND_TASKS - before) == 1
        assert not BACKGROUND_TASKS - before and "a-plan" not in P._running
    _run(one())


def test_a_long_step_is_still_running_to_another_copy(drawn, monkeypatch):  # noqa: F811
    db, _ = drawn
    seen = []

    async def ready(self, *a):
        return None

    async def change(host, command, **kw):
        plan_id = P.listing(db, "ada")[0]["id"]
        monkeypatch.setattr(P, "_QUIET", timedelta(seconds=0.3))
        await asyncio.sleep(1)                      # longer than a plan may be quiet
        mine, P._running = P._running, {}           # as another copy, which only has the database
        db.expire_all()
        try:
            seen.append((P.listing(db, "ada")[0]["state"], await P.recover(lambda row: "ada")))
        finally:
            P._running = mine
        assert plan_id in mine
        return {"output": "done", "exit_code": 0}
    monkeypatch.setattr(P._Run, "ready", ready)
    monkeypatch.setattr(P, "_SAYS_SECONDS", 0.05)
    monkeypatch.setattr(H, "change", change)
    monkeypatch.setattr(H, "pick", lambda name, *a, **k: {"name": name, "address": "10.1.0.5", "backend": "ssh"})
    parsed = P.parse({"title": "x", "steps": [{"on": "Desk", "do": "uptime", "undo": "true"}]})
    card = P.shown(parsed, "ada")
    got = _run(P.carry_out(parsed, owner="ada", seen=card["targets"], paths=P.edges(card)))
    assert got["ok"], json.dumps(got)
    assert seen == [("running", 0)] and P._running == {}
