# SPDX-License-Identifier: AGPL-3.0-or-later
"""*Put it back* pressed twice undoes each step once.

Two presses read the plan at the same moment. The one that comes second to the
work finds the plan changed since it read it and does nothing, also when the
first could not put everything back and there is still something left.

Driven: `infra_plan.put_back` on a kept plan in the real database, with the
machines' side of it standing in.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from src import infra as I
from src import infra_plan as P
from test_a_person_maps_their_infrastructure import world  # noqa: F401  (fixture)
from test_a_plans_card_says_everything_it_puts_on_the_map import RACK

PLAN = {"title": "Two files", "steps": [{"on": "Rack", "do": "touch /srv/a", "undo": "rm /srv/a"},
                                        {"on": "Rack", "do": "touch /srv/b", "undo": "rm /srv/b"}]}


def test_two_presses_at_once_undo_each_step_once(world, monkeypatch):
    monkeypatch.setattr(P, "_map", lambda db, owner, agent: [RACK])
    plan = P.parse(PLAN)
    plan_id = P._begin("ada", "chat-1", plan, P.card(plan, [RACK]))
    P._keep(plan_id, state="done", saved={}, made=[], results=[
        {"step": n, "on": "Rack", "ok": True, "state": "done", "undo": f"rm /srv/{f}"} for n, f in ((1, "a"), (2, "b"))])
    undone = []

    async def go():
        both_read, first_done = asyncio.Barrier(2), asyncio.Event()

        async def ready(self, steps, checks):
            if await both_read.wait():
                await first_done.wait()

        async def act(self, act, **_):
            undone.append(act["do"])
            return {"ok": act["do"] != "rm /srv/a", "said": "exit 1"}
        monkeypatch.setattr(P._Run, "ready", ready)
        monkeypatch.setattr(P._Run, "act", act)

        async def press():
            try:
                return await P.put_back("ada", plan_id)
            except I.InfraRefused as e:
                return e
            finally:
                first_done.set()
        return await asyncio.gather(press(), press())
    said = asyncio.run(asyncio.wait_for(go(), 30))
    assert undone == ["rm /srv/b", "rm /srv/a"], undone
    assert sorted(getattr(s, "status", 200) for s in said) == [200, 409]
