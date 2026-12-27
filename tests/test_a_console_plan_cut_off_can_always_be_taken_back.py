# SPDX-License-Identifier: AGPL-3.0-or-later
"""A change on a console that was cut off is taken back, by `recover` or by the
person's own press (`src/infra_plan.py`): also when the chat it was made in is gone,
and when the first try to take it back did not get in."""
import asyncio
import json
from datetime import timedelta
from types import SimpleNamespace

import pytest

from console_bench import bench, run, world  # noqa: F401
from src import console_trials as T
from src import consoles as C
from src import infra_plan as P
from src.agent_tools import infra_tools as IT
from test_a_console_change_is_rehearsed_shown_and_taken_back import plan, ready  # noqa: F401


def test_it_is_taken_back_when_its_chat_is_gone(ready, monkeypatch):  # noqa: F811
    assert ready.call("rehearse")["exit_code"] == 0
    before = ready.state("Switch")["config"]
    got = ready.call("change")
    from core.database import InfraPlan, Session
    row = ready.db.query(InfraPlan).filter(InfraPlan.id == got["infra_plan"]).one()
    results = json.loads(row.results)[:1]
    results[0].update(state="running", ok=False)
    row.results, row.state = json.dumps(results), "running"
    ready.db.query(Session).filter(Session.id == row.session_id).delete()
    ready.db.commit()
    import src.auth_manager_access as AM
    monkeypatch.setattr(AM, "shared_auth_manager", lambda: SimpleNamespace(users={"bob": {}, "ada": {}}))
    monkeypatch.setattr(P, "_QUIET", timedelta(seconds=-1))
    told = []
    monkeypatch.setattr(P, "_tell", lambda owner, plan_id, said: told.append((owner, said)))
    assert run(P.recover(P.owner_of)) == 1
    assert ready.state("Switch")["config"] == before and told[0][0] == "ada" and "put back" in told[0][1]


def test_what_a_stop_could_not_take_back_the_person_still_can(ready, monkeypatch):  # noqa: F811
    assert ready.call("rehearse")["exit_code"] == 0
    before = ready.state("Switch")["config"]
    text = json.dumps({"action": "change", **plan()})
    card = IT.card_summary(text, "ada")
    real, back = T._type, T.take_back

    async def slow(s, lines, **kw):
        await real(s, lines[:3], **kw)
        await asyncio.sleep(30)

    async def busy(*a, **kw):
        return {"ok": False, "said": "Someone else is on that console now."}
    monkeypatch.setattr(T, "_type", slow)
    monkeypatch.setattr(T, "take_back", busy)

    async def go():
        task = asyncio.create_task(IT.run_infra(text, owner="ada", session_id="chat-1", shown=card))
        while "description uplink" not in ready.entered("Switch"):
            await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        while C._open or P.listing(ready.db, "ada")[0]["state"] == "running":
            await asyncio.sleep(0.1)
            ready.db.expire_all()
    run(go())
    left = P.listing(ready.db, "ada")[0]
    assert left["state"] == "failed" and left["can_put_back"]
    monkeypatch.setattr(T, "_type", real)
    monkeypatch.setattr(T, "take_back", back)
    run(P.put_back("ada", left["id"]))
    assert ready.state("Switch")["config"] == before
