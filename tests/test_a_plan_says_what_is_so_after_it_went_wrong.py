# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plan that ends badly says what is still changed, and what it can't know.

A step of several commands that fails partway, a way back the machine itself could not
run, a service that answers with an error of its own, a connection that breaks and a
Pantheon that is killed all leave something behind, or may. Each is said, none is called
put back, and an undo that may have run already is not run twice.

Driven: the real tool, map, card and change gate, on machines that are folders of this
computer (`host_standin.py`), and a real web server.
"""
from __future__ import annotations

import asyncio
import json
import os
import signal
from datetime import timedelta

import pytest

from host_standin import wait_for, yard  # noqa: F401  (fixture)
from src import host_ssh as S
from src import infra_gear as G
from src import infra_plan as P
from test_a_person_maps_their_infrastructure import world  # noqa: F401  (fixture)


def _cut_off(yard, **over):  # noqa: F811
    """A step on the firewall that shuts Pantheon out."""
    m = yard.rack
    return {"title": "Tighten the firewall", "steps": [
        {"on": "Rack", "do": f"mv {m.way_in} {m.dir}/shut # firewall", "undo": f"mv {m.dir}/shut {m.way_in}", **over}]}


def test_a_step_that_failed_partway_is_not_called_put_back(yard):  # noqa: F811
    f = yard.rack.dir / "first"
    out = yard.go({"title": "x", "steps": [{"on": "Rack", "do": f"touch {f} && false", "undo": f"rm {f}"}]})
    assert f.exists() and "Nothing needed putting back" not in out["output"]
    assert "Step 1 is several commands and one of them failed" in out["output"] and yard.plans()[0]["state"] == "failed"
    # One command that failed did nothing that is known of, and the step before it goes back.
    out = yard.go({"title": "x", "steps": [{"on": "Shelf", "do": f"touch {yard.shelf.dir}/a", "undo": f"rm {yard.shelf.dir}/a"},
                                           {"on": "Rack", "do": "false"}]})
    assert "What was done was put back." in out["output"] and yard.plans()[0]["state"] == "put_back"


def test_a_way_back_the_machine_could_not_run_is_said_to_be_open(yard):  # noqa: F811
    m = yard.rack
    out = yard.go(_cut_off(yard, undo=f"mv {m.dir}/shut {m.way_in} && false"))
    assert m.timers() == ["undone"] and "tried to put it back and that failed" in out["output"]
    assert "Nothing needed putting back" not in out["output"] and yard.plans()[0]["state"] == "failed"
    m.way_in.write_text("open")
    out = yard.go(_cut_off(yard))
    assert "The machine put its own step back" in out["output"] and yard.plans()[0]["state"] == "put_back" and m.way_in.exists()


@pytest.mark.parametrize("code,unsure", [(302, True), (303, True), (500, True), (502, True), (504, True),
                                         (400, False), (401, False), (404, False), (409, False), (501, False)])
def test_an_error_that_can_come_after_the_change_was_made_leaves_it_unknown(yard, code, unsure):  # noqa: F811
    yard.api.answer = lambda method, path, body: (code, {"said": "no"}, ("Location", "/"))
    out = yard.go({"title": "x", "steps": [{"on": "Edge", "request": "POST /api/things", "body": {"a": 1}, "undo": "DELETE /api/things/a"}]})
    assert out["exit_code"] == 1 and yard.plans()[0]["state"] == ("failed" if unsure else "put_back")
    assert ("may have changed something" in out["output"]) is unsure
    assert [a[0] for a in yard.api.asked] == ["POST"], "it is not sent again"


@pytest.mark.parametrize("body,failed", [
    ('{"error": true, "message": "quota"}', True), ('{"ok": false}', True), ('{"data": null, "errors": [{"message": "no"}]}', True),
    ('{"status": "fail"}', True), ('{"error": false, "ok": true, "errors": []}', False), ('{"errors": 0, "error": null}', False),
])
def test_an_answer_that_says_inside_that_it_failed_is_a_failure(body, failed):
    assert bool(G.failed_inside(body)) is failed


def _killed(yard, plan, when):  # noqa: F811
    """Pantheon as a process of its own, killed as soon as `when()`, and started again."""
    card = yard.card(plan)
    child = os.fork()
    if not child:
        try:
            asyncio.run(yard.change(plan, card=card))
        finally:
            os._exit(0)
    wait_for(when)
    os.kill(child, signal.SIGKILL)
    os.waitpid(child, 0)


@pytest.fixture()
def restarted(monkeypatch):
    def go():
        monkeypatch.setattr(P, "_BEGAN", P._now())
        monkeypatch.setattr(P, "_QUIET", timedelta(seconds=-1))
        told = []
        monkeypatch.setattr(P, "_tell", lambda *said: told.append(said))
        asyncio.run(P.say_cut(lambda row: "ada"))
        return told
    return go


def test_a_plan_cut_off_with_pantheon_is_told_and_its_step_is_not_called_running(yard, restarted):  # noqa: F811
    m, a = yard.rack, yard.shelf.dir / "a"
    plan = _cut_off(yard)
    plan["steps"].insert(0, {"on": "Shelf", "do": f"touch {a}", "undo": f"rm {a}"})
    _killed(yard, plan, lambda: not m.way_in.exists())
    wait_for(m.way_in.exists)                       # the machine put it back, with nobody asking
    told = restarted()
    left = yard.plans()[0]
    assert left["state"] == "stopped" and "stopped partway" in left["said"] and left["can_put_back"]
    assert [r["state"] for r in left["results"]] == ["done", "unknown"] and "put it back by itself" in left["results"][1]["said"]
    assert len(told) == 1 and told[0][0] == "ada" and "Tighten the firewall" in told[0][2]
    assert restarted() == [], "told once"
    said = asyncio.run(P.put_back("ada", left["id"]))
    assert "What was done was put back. Step 2 may have changed something" in said and not a.exists()


def test_an_undo_that_may_have_run_is_not_run_again(yard, restarted):  # noqa: F811
    f = yard.shelf.dir / "log"
    _killed(yard, {"title": "x", "steps": [
        {"on": "Shelf", "do": f"touch {f}", "undo": f"echo undone >> {f}; sleep 5"}, {"on": "Rack", "do": "false"}]},
        lambda: f.exists() and f.read_text())
    assert restarted() == [], "it still runs on its machine, so nothing is said to be cut off"
    left = yard.plans()[0]
    assert left["state"] == "running" and not left["can_put_back"] and f.read_text() == "undone\n"
    # As where its machine keeps no jobs: nobody can say how it ended.
    from core.database import HostLongJob
    yard.db.query(HostLongJob).delete()
    yard.db.commit()
    assert len(restarted()) == 1
    left = yard.plans()[0]
    assert left["results"][0]["back"] == "unknown" and not left["can_put_back"] and f.read_text() == "undone\n"


def test_two_plans_do_not_change_one_machine_at_once(yard):  # noqa: F811
    conf = yard.rack.dir / "conf"
    conf.write_text("old\n")
    first = {"title": "First", "steps": [{"on": "Rack", "do": f"cp {conf} {conf}.was; echo first >> {conf}", "undo": f"mv {conf}.was {conf}"},
                                         {"on": "Rack", "do": "sleep 1; false"}]}
    second = {"title": "Second", "steps": [{"on": "Rack", "do": f"echo second >> {conf}", "undo": f"sed -i /second/d {conf}"}]}
    elsewhere = {"title": "Elsewhere", "steps": [{"on": "Shelf", "do": f"touch {yard.shelf.dir}/a"}]}

    async def go():
        one = asyncio.create_task(yard.change(first))
        while "first" not in conf.read_text():
            await asyncio.sleep(0.05)
        no, other = await yard.change(second), await yard.change(elsewhere)
        return no, other, await one
    no, other, one = asyncio.run(go())
    assert no["exit_code"] == 1 and "Another plan is changing “Rack” now" in no["output"], no
    assert other["exit_code"] == 0 and "put back" in one["output"] and conf.read_text() == "old\n"
    assert yard.go(second)["exit_code"] == 0 and conf.read_text() == "old\nsecond\n", "and it runs when that is done"


@pytest.mark.parametrize("said,unknown", [
    ("client_loop: send disconnect: Broken pipe", True), ("Connection to 10.0.0.5 closed by remote host.", True),
    ("Timeout, server 10.0.0.5 not responding.", True), ("", True),
    ("ssh: connect to host 10.0.0.5 port 22: Connection refused", False), ("ops@10.0.0.5: Permission denied (publickey).", False),
    ("kex_exchange_identification: Connection closed by remote host", False), ("Connection reset by 10.0.0.5 port 22", False),
])
def test_a_connection_that_broke_after_it_was_open_leaves_the_step_unknown(monkeypatch, tmp_path, said, unknown):
    ssh = tmp_path / "ssh"
    ssh.write_text(f"#!/bin/sh\n[ -z '{said}' ] || echo '{said}' >&2\nexit 255\n")
    ssh.chmod(0o755)
    monkeypatch.setattr(S, "_argv", lambda *a: [str(ssh)])
    monkeypatch.setattr(S, "offered_kex", lambda: [])
    host = {"id": "a" * 20, "name": "box", "backend": "tailscale", "address": "box", "options": {"host_key": "ssh-ed25519 AAAA"}}
    got = asyncio.run(S.run(host, "change", "touch /tmp/x"))
    assert got["exit_code"] == 1 and bool(got.get("unknown")) is unknown
    assert not asyncio.run(S.run(host, "diag", "disk")).get("unknown"), "a question changes nothing"


def test_a_plan_of_typed_lines_and_commands_is_cut_off_step_by_step(yard, monkeypatch):  # noqa: F811
    """What is typed is one to take back; a command beside it, with no way back, may have run."""
    from core.database import InfraPlan
    typed = {"on": "Switch", "type": ["vlan 30"], "undo": {"type": ["no vlan 30"]}}
    plan = {"title": "x", "steps": [typed, {"on": "Rack", "do": "touch a"}], "add": [], "check": []}
    done = {"step": 1, "on": "Switch", "ok": True, "state": "done", "undo": "no vlan 30"}
    now = {"step": 2, "on": "Rack", "ok": False, "state": "running"}
    plan_id = P._begin("ada", "chat-1", plan, {})
    monkeypatch.setattr(P, "_QUIET", timedelta(seconds=-1))
    for results, states in (([done, now], ["done", "unknown"]), ([{**done, "ok": False, "state": "running"}], ["failed"])):
        P._keep(plan_id, results=results, state="running")
        row = yard.db.query(InfraPlan).one()
        yard.db.refresh(row)
        P._count_cut(yard.db, row)
        got = json.loads(row.results)
        assert [r["state"] for r in got] == states and P._to_undo(got[0]) and row.state == "stopped"
    # And when it is stopped by hand instead.
    undone, kept = [], {}

    class Run:
        saved, secret, sessions = {}, [], {}

        async def act(self, act, **_):
            undone.append(act["type"])
            return {"ok": True, "said": "as it was"}

        async def written(self):
            pass
    entry = {"id": "s", "name": "Switch", "kind": "switch", "url": ""}
    steps = [{**typed, "entry": entry}, {"on": "Rack", "do": "touch a", "entry": {**entry, "name": "Rack"}}]
    monkeypatch.setattr(P, "_keep", lambda plan_id, **fields: kept.update(fields))
    asyncio.run(P._called_off(Run(), steps, [dict(done), dict(now)], plan_id))
    assert undone == [["no vlan 30"]] and kept["state"] == "failed" and "Step 2 may have changed something" in kept["said"]


def test_a_change_the_machine_refused_is_not_one_that_may_have_run(monkeypatch):
    """Its first answer was lost, and asked again the machine says that it never ran."""
    from src import hosts as H
    said = iter([{"error": "The connection was lost.", "exit_code": 1}, {"guard": "failed", "exit_code": 1}])

    async def change(host, line, **more):
        return next(said)

    async def fine(host, root=False):
        return None
    monkeypatch.setattr(H, "change", change)
    monkeypatch.setattr(H, "guard_problem", fine)
    got = asyncio.run(H.change_guarded({"name": "Rack"}, "ufw enable", "ufw disable", seconds=0.01))
    assert "refused it, so nothing was changed" in got["error"]
    assert not H._lost(got) and not got["unknown"] and not got["put_back"]


@pytest.mark.parametrize("body,failed", [
    ('{"error": "0"}', False), ('{"errors": "none"}', False), ('{"error": null, "ok": true}', False), ('{"errors": []}', False),
    ('{"error": true}', True), ('{"ok": false}', True), ('{"errors": ["no such rule"]}', True), ('{"error": "none of these exist"}', True),
])
def test_an_answer_that_says_there_is_no_error_is_no_failure(body, failed):
    assert bool(G.failed_inside(body)) is failed
