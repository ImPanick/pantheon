# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plan is held to the zones a person drew before its card is shown (`B2798`).
What an earlier step saved is known only while it runs, so a step it is put into is
held to them again with it, before the step runs (`infra_plan._Run`)."""
import pytest

from src import hosts as H
from src import infra as I
from src import infra_plan as P
from src import infra_request as R
from src import zones as Z
from test_a_person_maps_their_infrastructure import _run, world  # noqa: F401
from test_zones_are_drawn_and_kept import HOME, SHOW, drawn  # noqa: F401

SAVES = {"on": "Shop", "request": "GET /api/where", "save": {"to": "data.at"}}


def _step(db, step):
    parsed = P.parse({"title": "x", "steps": [SAVES, step]})
    assert not P.shown(parsed, "ada").get("problem")
    _, steps, _ = P.fit(parsed, P._map(db, "ada", None))
    return steps[1]


@pytest.fixture()
def sent(monkeypatch):
    out = []

    async def change(host, command, **kw):
        out.append(command)
        return {"output": "done", "exit_code": 0}

    async def send(place, entry, req, *, saved=None, **kw):
        out.append(R.words(R._fill(req, saved)))
        return {"status": 200, "ok": True, "body": "{}", "text": "ok", "location": "", "cookies": {}, "hidden": [], "heads": {}, "unknown": False}
    monkeypatch.setattr(H, "change", change)
    monkeypatch.setattr(H, "pick", lambda name, *a, **k: {"name": name, "address": "10.1.0.5", "backend": "ssh"})
    monkeypatch.setattr(R, "send", send)
    return out


@pytest.mark.parametrize("step", [
    {"on": "Desk", "do": "curl -fsS http://{to}:8080/ready", "undo": "true"},
    {"on": "Shop", "request": "POST /api/rules", "body": {"action": "allow", "source": "10.1.0.0/24", "destination": "{to}"},
     "undo": "DELETE /api/rules/1"}])
def test_a_step_that_would_cross_an_edge_with_it_does_not_run(drawn, sent, step):  # noqa: F811
    db, _ = drawn
    act = _step(db, step)

    def go(value):
        run = P._Run("ada", "chat-1", None, None)
        run.names, run.saved = {"to"}, {"to": value}
        return _run(run.act({**act, "n": 2, "login": None}))
    got = go("10.2.0.5")
    assert not got["ok"] and "no line" in got["said"] and sent == []
    assert go("10.1.0.9")["ok"] and len(sent) == 1
    Z.line("ada", HOME, SHOW, True, admin=True)
    assert go("10.2.0.5")["ok"] and len(sent) == 2


def test_a_plain_id_stays_one(drawn, sent):  # noqa: F811
    db, _ = drawn
    act = _step(db, {"on": "Shop", "request": "POST /api/rules/{to}/apply", "undo": "DELETE /api/rules/{to}"})
    run = P._Run("ada", "chat-1", None, None)
    run.names, run.saved = {"to"}, {"to": "7"}
    assert _run(run.act({**act, "n": 2, "login": None}))["ok"]
    assert _run(run.act({**act["undo"], "n": 2, "back": True, "login": None}))["ok"]
    assert [s.splitlines()[0] for s in sent] == ["POST /api/rules/7/apply", "DELETE /api/rules/7"]
