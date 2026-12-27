# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2931`. "Is everything all right?", "which of them still run the old firmware?": one
question to every machine, told together, and a machine that did not answer is said to be
one nobody knows about, not one that is well."""
from __future__ import annotations

import asyncio

import pytest

from src import hosts as H
from src.agent_tools import hosts_tools as HT

HOSTS = ["loom", "kiln", "anvil", "forge"]


@pytest.fixture
def four(monkeypatch):
    asked, busy = [], [0, 0]
    monkeypatch.setattr(H, "may_use", lambda owner: True)
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    monkeypatch.setattr(H, "list_hosts", lambda owner, **kw: [{"name": n} for n in HOSTS])

    def pick(name, owner, *, admin, look=False):
        if name not in HOSTS:
            raise H.HostError(f"No host you may reach is called “{name}”.")
        return {"id": name, "name": name}

    async def diagnose(host, verb, arg=""):
        asked.append((host["name"], verb, arg))
        busy[0] += 1
        busy[1] = max(busy)
        await asyncio.sleep(0.01)
        busy[0] -= 1
        return {"loom": {"output": "Nothing is wrong in what was looked at.", "exit_code": 0}, "kiln": {"output": "Nothing is wrong in what was looked at.\n", "exit_code": 0},
                "anvil": {"output": "Not right here:\n- /var is at 97%", "exit_code": 0}, "forge": {"error": "it is not reachable"}}[host["name"]]
    monkeypatch.setattr(H, "pick", pick)
    monkeypatch.setattr(H, "diagnose", diagnose)
    return asked


def ask(**kw):
    return asyncio.run(HT.run_host(kw, owner="ada"))


@pytest.mark.parametrize("host", ["all", "ALL", "every host", "*"])
def test_everything_is_asked_and_alike_is_told_together(four, host):
    got = ask(action="diagnose", host=host, verb="health")
    assert sorted(a[0] for a in four) == sorted(HOSTS)
    said = got["output"]
    assert got["exit_code"] == 0 and "loom, kiln:\nNothing is wrong" in said and "anvil:\nNot right here:\n- /var is at 97%" in said
    assert "No answer from: forge (it is not reachable). Say so" in said


def test_some_by_name_and_one_nobody_knows(four):
    got = ask(action="diagnose", host=["loom", "anvil", "printer"], verb="connects", arg="10.0.0.5:53")
    assert sorted(four) == [("anvil", "connects", "10.0.0.5:53"), ("loom", "connects", "10.0.0.5:53")]
    assert "called “printer”" in got["output"]
    four.clear()
    assert ask(action="diagnose", host=["loom"], verb="health")["host"] == "loom" and len(four) == 1


def test_a_change_never_goes_to_all_of_them(four):
    for call in ({"action": "fix", "host": ["loom", "kiln"], "found": "x", "steps": ["true"], "check": {"verb": "disk"}},
                 {"action": "play", "host": ["loom", "kiln"], "playbook": "p", "found": "x"}):
        assert "one host at a time" in ask(**call)["error"]
    assert ask(action="fix", host="all", found="x", steps=["true"], check={"verb": "disk"}).get("error")
    assert four == []


def test_a_machine_named_all_is_itself(four, monkeypatch):
    HOSTS.append("all")
    try:
        monkeypatch.setattr(H, "diagnose", lambda host, verb, arg="": _said(host["name"]))
        assert ask(action="diagnose", host="all", verb="disk")["host"] == "all"
    finally:
        HOSTS.remove("all")


async def _said(name):
    return {"output": name, "exit_code": 0}


def test_long_answers_are_cut_where_it_is_said(four, monkeypatch):
    async def long(host, verb, arg=""):
        return {"output": "\n".join(f"{host['name']} line {n}" for n in range(3000)), "exit_code": 0}
    monkeypatch.setattr(H, "diagnose", long)
    said = ask(action="diagnose", host="all", verb="log_search", arg="x")["output"]
    assert len(said) < HT.ALL_CHARS + 1500 and said.count("ask this one alone") == 4


@pytest.mark.parametrize("arg", ["$(touch /tmp/x)", "a; touch /tmp/x", "`id`", "x\ntouch /tmp/x", "a|b", "/var/log > /etc/x", "&"])
def test_a_question_to_all_runs_nothing_on_one_reached_by_tailscale(monkeypatch, arg):
    """Tailscale SSH has no forced command, so a login shell reads what is sent: what a
    question holds is one word there, or the question is refused here."""
    import shlex
    from src import host_ssh as S
    sent = []

    async def run(host, tier, line, **kw):
        sent.append(S._argv(host, tier, __import__("pathlib").Path("/nowhere"), line, ["mlkem768x25519-sha256"])[-1])
        return {"output": "asked", "exit_code": 0}
    host = {"id": "h1", "name": "loom", "backend": "tailscale", "address": "100.64.0.9", "options": {}}
    monkeypatch.setattr(S, "run", run)
    monkeypatch.setattr(S, "_bin", lambda name: "/usr/bin/ssh")
    monkeypatch.setattr(H, "may_use", lambda owner: True)
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    monkeypatch.setattr(H, "list_hosts", lambda owner, **kw: [host, {**host, "id": "h2", "name": "kiln"}])
    monkeypatch.setattr(H, "pick", lambda name, owner, **kw: {**host, "name": name})
    for verb in ("logs", "service", "path", "lookup", "health"):
        ask(action="diagnose", host="all", verb=verb, arg=arg)
    for line in sent:
        words = shlex.split(line)
        plain = shlex.join(words) == line or not set(line) & set("$`;|&<>\n(){}")
        assert plain, f"a shell there reads more than one command in {line!r}"
