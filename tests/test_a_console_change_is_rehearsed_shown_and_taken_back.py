# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2796`. A change on a console: rehearsed on a spare, shown with what it can
take down, typed, checked, and taken back. And every way to have it typed without
one of those.

The owner, 2026-12-25: *"zero destructive commands unless backed up by tested blast
radius, and other failsafes"*."""
import asyncio
import json
from datetime import timedelta

import pytest

from console_bench import bench, run, world  # noqa: F401
from src import console_trials as T
from src import consoles as C
from src import infra as I
from src import infra_plan as P
from src.agent_tools import infra_tools as IT
from src.tool_capabilities import ToolEffect, asks_every_time, capabilities_for_action

UP = ["configure terminal", "interface Ethernet1", "description uplink", "end"]
BACK = ["configure terminal", "interface Ethernet1", "description old", "end"]
SEES = [{"on": "Switch", "say": "show running-config", "expect": "description uplink"}]


def plan(**over):
    return {"title": "Name the uplink", "steps": [{"on": "Switch", "type": UP, "undo": BACK}], "check": SEES, **over}


@pytest.fixture()
def ready(bench):  # noqa: F811
    """Both consoles tried, quickly."""
    async def both():
        for name in ("Switch", "Spare"):
            bench.set_up(name)
            await C.try_it("ada", bench.ids[name])
    run(both())

    def call(action, body=None, shown=True, session="chat-1"):
        text = json.dumps({"action": action, **(body or plan())})
        card = IT.card_summary(text, "ada") if shown is True else shown
        bench.card = card
        return run(IT.run_infra(text, owner="ada", session_id=session, shown=card))
    bench.call = call
    bench.typed = lambda name="Switch": [ln for ln in bench.entered(name) if not ln.startswith("show ") and ln not in ("exit", "enable")]
    return bench


def test_the_whole_way(ready):
    # Not rehearsed: said before any card is shown, and nothing runs with one.
    early = P.early(json.dumps({"action": "change", **plan()}), "ada")
    assert "not rehearsed yet" in early
    assert ready.call("change")["exit_code"] == 1 and ready.typed() == []

    got = ready.call("rehearse")
    assert got["exit_code"] == 0, got
    assert ready.card["rehearsal"] and ready.card["approve_label"] == "Rehearse" and "“Spare”" in ready.card["console"]["lead"]
    assert ready.typed() == []                                          # the real one was only looked at
    assert ready.typed("Spare") == UP + BACK
    assert "It passed" in got["output"] and "differs from “Switch” in" in got["output"] and "line by line" in got["output"]
    assert "   description old" in ready.state("Spare")["config"]

    got = ready.call("change")
    assert got["exit_code"] == 0, got
    card = ready.card
    assert card["console"]["touches"] == ["Console server", "Pantheon box", "Storage"]
    assert "highest-privilege" in card["console"]["lead"] and any("It passed" in s for s in card["console"]["proof"])
    assert ready.typed() == UP and "   description uplink" in ready.state("Switch")["config"]
    assert "not saved on the device" in got["output"]
    assert not any("$6$" in str(x) or "hunter2" in str(x) or "Pw-console" in str(x) for x in (got, card, ready.audit))

    # The person's own press puts it back, held against how it was.
    run(P.put_back("ada", got["infra_plan"]))
    assert ready.typed() == UP + BACK and "   description old" in ready.state("Switch")["config"]
    done = [kw["detail"] for a, kw in ready.audit if a == "console_change"]
    assert [d["undo"] for d in done] == [False, True] and "line by line" in done[1]["outcome"]


def test_the_evidence_is_for_exactly_this(ready):
    assert ready.call("rehearse")["exit_code"] == 0

    def refused(body=None):
        return P.early(json.dumps({"action": "change", **(body or plan())}), "ada")
    assert refused() is None
    other = {**plan()["steps"][0]}
    for body in (plan(steps=[{**other, "type": [*UP[:-1], "shutdown", "end"]}]), plan(steps=[{**other, "undo": BACK[:-1]}]),
                 plan(check=[{**SEES[0], "expect": "description"}])):
        assert "not rehearsed yet" in refused(body)
    I.add(ready.db, "ada", {"name": "Backup"})
    I.connect(ready.db, "ada", "Switch", "Backup")              # something new depends on it
    assert "not rehearsed yet" in refused()
    I.disconnect(ready.db, "ada", "Switch", "Backup")
    assert refused() is None
    from core.database import InfraConsole, InfraRehearsal
    row = ready.db.query(InfraRehearsal).one()
    row.created_at -= T.FRESH + timedelta(minutes=1)
    ready.db.commit()
    assert "more than 7 days ago" in refused()
    row.created_at += T.FRESH + timedelta(minutes=1)
    c = ready.db.query(InfraConsole).filter(InfraConsole.entry_id == ready.ids["Switch"]).one()
    c.facts = json.dumps({**json.loads(c.facts), "version": "4.3.0"})       # upgraded since
    ready.db.commit()
    assert "not rehearsed yet" in refused()


@pytest.mark.parametrize("spare,words", [
    ({"twin": False}, "no spare like it"), ({"apollo": "look"}, "no spare like it")])
def test_without_a_spare_like_it_the_person_types(ready, spare, words):
    ready.set_up("Spare", **spare)
    said = P.early(json.dumps({"action": "rehearse", **plan()}), "ada")
    assert words in said and "the person types them" in said


def test_a_spare_on_another_version_or_the_same_device_is_none(ready):
    whole = I.entries(ready.db, "ada", admin=True)
    me, spare = (next(e for e in whole if e["name"] == n) for n in ("Switch", "Spare"))
    assert T.spare_for(me, whole)["name"] == "Spare"
    for facts in ({"version": "4.2.2"}, {"model": "EX-24"}, {"serial": me["console"]["facts"]["serial"]}, {"serial": ""}):
        kept = dict(spare["console"]["facts"])
        spare["console"]["facts"].update(facts)
        with pytest.raises(C.ConsoleRefused):
            T.spare_for(me, whole)
        spare["console"]["facts"] = kept


@pytest.mark.parametrize("spare,words", [
    ({"refuse": "description uplink"}, "did not take"), ({"ask_on": "description uplink"}, "Pantheon answers no question")])
def test_a_rehearsal_that_goes_wrong_is_no_evidence(ready, spare, words):
    ready.set("Spare", **spare)
    got = ready.call("rehearse")
    assert got["exit_code"] == 1 and words in got["output"] and "did not pass" in got["output"]
    assert "did not go well" in P.early(json.dumps({"action": "change", **plan()}), "ada")
    assert "DONE" not in str(ready.entered("Spare")) and "A:y" not in ready.entered("Spare")


def test_an_undo_that_does_not_undo_is_found_on_the_spare(ready):
    got = ready.call("rehearse", plan(steps=[{"on": "Switch", "type": UP, "undo": [*BACK[:2], "description other", "end"]}]))
    assert got["exit_code"] == 1 and "is not what it was before" in got["output"]


def test_what_goes_wrong_on_the_real_one_is_taken_back(ready):
    assert ready.call("rehearse")["exit_code"] == 0
    before = ready.state("Switch")["config"]
    ready.set("Switch", refuse="^end$")                                      # it does not take the last line
    got = ready.call("change")
    assert got["exit_code"] == 1 and "What was done was put back" in got["error" if "error" in got else "output"]
    assert ready.state("Switch")["config"] == before


def test_a_failed_check_takes_it_back(ready):
    body = plan(check=[{"on": "Switch", "say": "show interfaces", "expect": "ok"}])
    assert ready.call("rehearse", body)["exit_code"] == 0
    before = ready.state("Switch")["config"]
    ready.set("Switch", break_check="description uplink")
    got = ready.call("change", body)
    assert got["exit_code"] == 1 and "does not say “ok”" in str(got)
    assert ready.state("Switch")["config"] == before


def test_another_device_on_the_cable_is_never_changed(ready):
    assert ready.call("rehearse")["exit_code"] == 0
    ready.set("Switch", serial="OTHER001")
    got = ready.call("change")
    assert got["exit_code"] == 1 and "not what was there" in str(got) and ready.typed() == []


def test_a_stop_in_the_middle_takes_it_back_and_a_hold_types_nothing(ready, monkeypatch):
    assert ready.call("rehearse")["exit_code"] == 0
    before = ready.state("Switch")["config"]
    text = json.dumps({"action": "change", **plan()})
    card = IT.card_summary(text, "ada")
    real = T._type

    async def slow(s, lines, **kw):
        if not kw.get("going_back"):
            await real(s, lines[:3])
            await asyncio.sleep(30)
        await real(s, lines, **kw)
    monkeypatch.setattr(T, "_type", slow)

    async def go():
        task = asyncio.create_task(IT.run_infra(text, owner="ada", session_id="chat-1", shown=card))
        while "description uplink" not in ready.entered("Switch"):
            await asyncio.sleep(0.1)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        for _ in range(300):
            if ready.state("Switch")["config"] == before and not C._open:
                return
            await asyncio.sleep(0.1)
        raise AssertionError("it was not taken back")
    run(go())
    assert P.listing(ready.db, "ada")[0]["state"] == "put_back"
    monkeypatch.setattr(T, "_type", real)
    ready.settings["consoles_stopped"] = True
    n = len(ready.entered("Switch"))
    got = run(IT.run_infra(text, owner="ada", session_id="chat-1", shown=card))
    assert "stopped" in got["output"] and len(ready.entered("Switch")) == n


def test_a_crash_in_the_middle_is_taken_back_at_the_next_start(ready, monkeypatch):
    assert ready.call("rehearse")["exit_code"] == 0
    before = ready.state("Switch")["config"]
    got = ready.call("change")
    from core.database import InfraPlan, Session
    row = ready.db.query(InfraPlan).filter(InfraPlan.id == got["infra_plan"]).one()
    results = json.loads(row.results)[:1]                       # as it is while the first step is being typed
    results[0].update(state="running", ok=False)
    for k in ("ran", "undo", "said"):
        results[0].pop(k, None)
    row.results, row.state = json.dumps(results), "running"
    ready.db.commit()
    told = []
    monkeypatch.setattr(P, "_tell", lambda owner, plan_id, said: told.append((owner, said)))
    assert run(P.recover(P.owner_of)) == 0                      # it may still be another copy's
    monkeypatch.setattr(P, "_QUIET", timedelta(seconds=-1))
    assert ready.db.query(Session).filter(Session.id == row.session_id).one().owner == "ada"
    assert run(P.recover(P.owner_of)) == 1
    assert ready.state("Switch")["config"] == before and told[0][0] == "ada"
    assert run(P.recover(P.owner_of)) == 0


# ── the map ──────────────────────────────────────────────────────────────────

def _map(bench):  # noqa: F811
    whole = I.entries(bench.db, "ada", admin=True)
    return next(e for e in whole if e["name"] == "Switch"), whole


def test_the_way_back_must_not_run_through_what_is_changed(bench):  # noqa: F811
    bench.set_up("Switch")
    me, whole = _map(bench)
    assert T.path_problem(me, whole) is None
    assert {e["name"] for e in T.touches(me, whole)} == {"Pantheon box", "Storage", "Console server"}
    I.disconnect(bench.db, "ada", "Management switch", "Console server")
    I.connect(bench.db, "ada", "Switch", "Management switch")
    assert "passes through “Switch”" in T.path_problem(*_map(bench))
    for name in ("Management switch",):
        I.disconnect(bench.db, "ada", "Switch", name)
    I.disconnect(bench.db, "ada", "Console server", "Switch")
    assert "does not show how" in T.path_problem(*_map(bench))
    bench.set_up("Switch", **{"from": ""})
    assert "does not say which machine Pantheon runs on" in T.path_problem(*_map(bench))
    bench.set_up("Switch", **{"from": bench.ids["Pantheon box"]})
    I.update(bench.db, "ada", "Pantheon box", {"inside": "Switch"})
    assert "could stop Pantheon itself" in T.path_problem(*_map(bench))


def test_what_other_consoles_go_through_is_nobodys_to_change_but_a_persons(bench):  # noqa: F811
    bench.set_up("Switch")
    whole = I.entries(bench.db, "ada", admin=True)
    server = next(e for e in whole if e["name"] == "Console server")
    assert "Only a person changes" in T.base_problem(server, whole)


def test_a_thing_nothing_depends_on_by_the_map_is_not_known(bench):  # noqa: F811
    bench.set_up("Switch")
    for other in ("Pantheon box", "Storage", "Console server"):
        I.disconnect(bench.db, "ada", "Switch", other)
    with pytest.raises(C.ConsoleRefused) as e:
        T.judge(*_map(bench))
    assert "is not known" in e.value.sentence


# ── what a model may write ───────────────────────────────────────────────────

STEP = {"on": "Switch", "type": UP, "undo": BACK}


@pytest.mark.parametrize("bad,words", [
    ({"steps": [{**STEP, "undo": None}]}, "undo"), ({"steps": [STEP, {"on": "x", "do": "ls", "undo": "ls"}]}, "only such steps"),
    ({"steps": [{**STEP, "do": "reboot"}]}, "one of them"), ({"check": []}, "needs a look there"),
    ({"check": ["Switch"]}, "needs a look there"), ({"check": [{"on": "Switch", "say": "show version"}]}, "expect"),
    ({"check": [*SEES, {"on": "Rack", "do": "ls"}]}, "look on it"),
    *(({"steps": [{**STEP, "type": [*UP, line]}]}, "left to a person") for line in (
        "erase startup-config", "wr e", "reload", "rel in 1", "do reload", "copy tftp: flash:", "write memory", "wr",
        "no username ops", "interface Management1", "int ma1", "boot system x", "bash", "ssh ops@192.0.2.1", "delete flash:x",
        "no ip ssh", "crypto key zeroize rsa", "line con 0", "format flash:", "configure replace flash:x", "tclsh")),
    *(({"steps": [{**STEP, "undo": [*BACK, line]}]}, "left to a person") for line in ("reload", "write erase")),
    ({"steps": [{**STEP, "type": ["show version\nreload"]}]}, "plain characters"),
    ({"steps": [{**STEP, "type": ["snmp-server community x rw"]}]}, "holds or sets a secret"),
    ({"steps": [{**STEP, "type": ["description a; reload"]}]}, "joins or redirects"),
    ({"steps": [{**STEP, "type": ["show version"]}]}, "only looks"),
    ({"steps": [{**STEP, "type": ["description x"] * 41}]}, "at most 40"),
    ({"steps": [{**STEP, "type": [{"a": "reload"}]}]}, "a list of lines")])
def test_a_plan_that_must_not_be_typed_is_no_plan(world, bad, words):  # noqa: F811
    db = world()
    for name in ("Switch", "Rack", "x"):
        I.add(db, "ada", {"name": name})
    whole = [{**e, "console": {"family": "show", "apollo": "change", "facts": {"serial": "1", "model": "m", "version": "2"}}} if e["name"] == "Switch" else
             {**e, "host": e["name"], "host_changes": True} for e in I.entries(db, "ada", admin=True)]
    db.close()
    for action in ("change", "rehearse"):
        args, problem = IT.parse_args({"action": action, **plan(**bad)})
        if not problem:         # what a line may say is a matter of the console it is for
            with pytest.raises(P.PlanRefused) as e:
                P.fit(args["plan"], whole)
            problem = str(e.value)
        assert words in problem, problem


def test_it_asks_every_time_and_counts_as_destructive():
    for action in ("change", "rehearse", "dry-run"):
        body = {"action": action, **plan()}
        assert asks_every_time("infra", json.dumps(body))
        assert ToolEffect.DESTRUCTIVE in capabilities_for_action("infra", body).effects


def test_no_card_no_person_no_change(ready):
    assert ready.call("rehearse", shown=None)["output"].startswith("Nothing was typed")
    assert ready.typed("Spare") == []
    assert ready.call("rehearse")["exit_code"] == 0
    assert "was not shown on a card" in ready.call("change", shown=None)["output"]
    assert "nobody typed" in ready.call("change", session="a-schedule")["output"]
    card = IT.card_summary(json.dumps({"action": "change", **plan()}), "ada")
    ready.set_up("Switch", suffix=":port9")                 # the way there is another than on the card
    assert ready.call("change", shown=card)["exit_code"] == 1
    assert ready.typed() == []


def test_apollo_is_told_what_this_network_is(ready):
    whole = IT.read_map("ada", None)
    about = {e["name"]: IT.about(e, whole) for e in whole}
    assert "highest-privilege" in about["Console server"] and "never a way around that" in about["Console server"]
    assert "infra rehearse" in about["Switch"] and "“say”" in about["Switch"] and "the spare" in about["Spare"]
    ready.set_up("Switch", apollo="look")
    whole = IT.read_map("ada", None)
    said = IT.about(next(e for e in whole if e["name"] == "Switch"), whole)
    assert "Changing anything there is the person's" in said
    got = run(IT.run_infra(json.dumps({"action": "read", "name": "Switch", "say": "show version"}), owner="ada", session_id="chat-1"))
    assert "Model number" in got["output"]
