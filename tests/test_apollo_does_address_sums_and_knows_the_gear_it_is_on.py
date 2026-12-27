# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2903`, `B2904` — address sums are worked out and not guessed, and a thing on the
map brings its maker's sheet along when it is named, and only then.

**Measured before this file:** nothing in the tree could split a network or say which
address is free, so a model did it in its head; and what a maker calls a thing was
for the model to remember.
"""
from __future__ import annotations

import ipaddress
import json
import random

import pytest

from src import addressing as A
from src import hosts as H
from src import infra as I
from src import infra_gear as G
from src import infra_words as W
from src.agent_tools import infra_tools as T
from test_a_person_maps_their_infrastructure import _run, _say, web, world  # noqa: F401  (fixtures)


# ── sums ─────────────────────────────────────────────────────────────────────

def test_a_network_is_split_to_the_last_bit():
    said = A.plan("172.16.8.0/22", parts=4)
    for row in ("172.16.8.0/24, usable 172.16.8.1 to 172.16.8.254, broadcast 172.16.8.255, mask 255.255.255.0, 254 machines", "172.16.11.0/24"):
        assert row in said
    assert "3 is not a power of two, so it makes 4" in A.plan("172.16.8.0/22", parts="3 networks")
    assert "2001:db8::/50" in A.plan("2001:db8::/48", parts=4)


@pytest.mark.parametrize("seed", range(25))
def test_networks_for_what_goes_in_them_fit_do_not_overlap_and_leave_the_rest_whole(seed):
    dice = random.Random(seed)
    whole = ipaddress.ip_network(f"10.{seed}.0.0/{dice.randint(18, 23)}")
    sizes = [("", dice.choice([1, 2, 3, 6, 7, 14, 30, 60, 100, 126])) for _ in range(dice.randint(1, 7))]
    rows, left = A.fit(whole, sizes)
    nets = [n for *_, n in rows]
    assert sorted(m for _, m, _ in rows) == sorted(m for _, m in sizes)
    for _, machines, net in rows:
        room = net.num_addresses - 2
        assert net.subnet_of(whole) and room >= machines and (net.num_addresses == 4 or room // 2 - 1 < machines)
    assert not any(a.overlaps(b) for i, a in enumerate(nets + left) for b in (nets + left)[i + 1:])
    assert sum(n.num_addresses for n in nets + left) == whole.num_addresses


@pytest.mark.parametrize("ask,words", [
    ({"network": "banana"}, "is not a network"), ({"network": "10.0.0.1"}, "Write it like"), ({"network": "10.0.0.0/30", "sizes": [50]}, "does not hold them all"),
    ({"network": "10.0.0.0/30", "parts": 8}, "too small"), ({"network": "10.0.0.0/8", "parts": 100000}, "from 2 to"), ({"network": "2001:db8::/48", "sizes": [5]}, "/64"),
    ({"network": "10.0.0.0/24", "sizes": ["office"]}, "how many machines"),
])
def test_a_sum_that_cannot_be_done_says_why(world, ask, words):  # noqa: F811
    out = _run(T.run_infra(json.dumps({"action": "addresses", **ask}), owner="ada", session_id="chat-1"))
    assert words in out["error"], out


@pytest.mark.parametrize("sizes", [[100, 50], {"office": 100, "guests": 50}, ["office 100", "guests: 50"], [{"name": "office", "machines": 100}, {"name": "guests", "hosts": 50}]])
def test_sizes_are_read_however_they_are_written(sizes):
    assert "10.9.0.0/25" in A.plan("10.9.0.0/24", sizes=sizes) and "10.9.0.128/26" in A.plan("10.9.0.0/24", sizes=sizes)


# ── which address is free ────────────────────────────────────────────────────

@pytest.fixture()
def lan(world, monkeypatch):  # noqa: F811
    """A network with one machine Apollo may ask, which has spoken to others."""
    db = world()
    world.settings["networks"] = [{"name": "Workshop", "cidrs": ["10.31.7.0/28"], "trust": "trusted", "hosts": []}]
    I.add(db, "ada", {"name": "Loom", "address": "10.31.7.2", "kind": "server"})
    I.add(db, "ada", {"name": "Kiln", "address": "10.31.7.3"})
    asked = []

    async def diagnose(host, verb, arg="", **kw):
        asked.append((host["name"], verb))
        return {"output": {"neighbours": "10.31.7.4 dev eth0 lladdr 02:00:00:00:00:04 REACHABLE\n10.31.7.5 dev eth0 FAILED\n10.99.0.1 dev eth0 STALE",
                           "leases": "10.31.7.6 spindle 02:00:00:00:00:06"}[verb], "exit_code": 0}
    monkeypatch.setattr(H, "diagnose", diagnose)
    monkeypatch.setattr(H, "pick", lambda name, *a, **k: {"name": name})
    real = T.read_map

    def with_host(owner, agent=None):
        return [{**e, "host": "loom-box"} if e["name"] == "Loom" else e for e in real(owner, agent)]
    monkeypatch.setattr(T, "read_map", with_host)
    yield asked
    db.close()


def test_a_free_address_is_one_nothing_known_uses_and_it_says_what_it_asked(lan):
    out = _run(T.run_infra(json.dumps({"action": "addresses", "network": "10.31.7.0/28"}), owner="ada", session_id="chat-1"))["output"]
    assert "10.31.7.2 (“Loom”)" in out and "10.31.7.4 (seen by “loom-box”)" in out and "10.31.7.6" in out.split("Not used")[0]
    free = out.split("Not used as far as anything here knows: ")[1].split(".\n")[0].split(", ")
    assert free[0] == "10.31.7.1" and "10.31.7.5" in free and not {"10.31.7.2", "10.31.7.3", "10.31.7.4", "10.31.7.6"} & set(free)
    assert "A machine that is off" in out and lan == [("loom-box", "neighbours"), ("loom-box", "leases")]


def test_an_untrusted_network_is_never_asked(lan, world):  # noqa: F811
    world.settings["networks"][0]["trust"] = "untrusted"
    from src import networks as N
    from src import person_networks as PN
    PN.forget()
    if not N.untrusted_refusal("10.31.7.2"):
        pytest.skip("this account's networks are not read here")
    _run(T.run_infra(json.dumps({"action": "addresses", "network": "10.31.7.0/28"}), owner="ada", session_id="chat-1"))
    assert lan == []


# ── the sheet comes with the thing ───────────────────────────────────────────

SHEETS = [{"name": "one", "fits": ["loomos"], "status": "published", "description": "d", "procedure": ["Weave with `GET /weave`."], "verification": ["It is woven."]},
          {"name": "two", "fits": ["loomos backup"], "status": "published", "description": "d", "procedure": ["Spool."]},
          {"name": "three", "fits": ["kiln"], "status": "published", "description": "d", "procedure": ["Fire."]}]


def test_the_sheet_that_fits_best_comes_first_and_words_inside_words_do_not_count():
    def names(**e):
        return [s["name"] for s in G.sheets_for({"name": "", "notes": "", "kind": "", "seen": None, **e}, None, SHEETS)]
    assert names(notes="LoomOS 4") == ["one"] and names(notes="LoomOS-Backup") == ["one", "two"] and names(notes="loomoses") == []
    assert names(name="Kiln", notes="runs LoomOS") == ["one", "three"]
    assert names(seen={"said": "It answers, titled “Kiln admin”"}) == ["three"]


def test_naming_a_thing_brings_its_sheet_and_nothing_else_does(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(G, "_sheets", lambda owner: SHEETS)
    db = world()
    I.add(db, "ada", {"name": "Quiet corner", "address": "10.31.7.9", "notes": "LoomOS 4"})
    db.close()
    said = "\n".join(m["content"] for m in W.turn_messages("ada", "is Quiet corner up?"))
    assert "Weave with `GET /weave`" in said and "Proof: It is woven." in said and "Fire." not in said
    assert "Weave" not in "\n".join(m["content"] for m in W.turn_messages("ada", "how do looms work?"))


def test_a_sheet_is_in_no_prompt_by_itself_and_is_found_when_looked_for():
    from services.memory.skills import describe_skill_gate, skill_gate
    sheet = {"name": "one", "fits": ["loomos"], "requires_toolsets": ["infra"]}
    assert skill_gate(sheet, active_toolsets={"infra"}) == {"gate": "fits", "tools": ["loomos"]}
    assert "A sheet for one kind of gear" in describe_skill_gate(skill_gate(sheet, active_toolsets={"infra"}))
    assert skill_gate({**sheet, "fits": []}, active_toolsets={"infra"}) is None


# ── one name for a machine, whichever tool asks ──────────────────────────────

def test_a_question_takes_the_name_the_map_has_and_a_change_does_not(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(H, "list_hosts", lambda *a, **k: [{"name": "box-7", "id": "h1", "owner": "ada"}])
    monkeypatch.setattr(H, "load", lambda i: {"id": i})
    monkeypatch.setattr(I, "entries", lambda *a, **k: [
        {"id": "1", "name": "Loom", "host": "box-7"}, {"id": "2", "name": "Kiln", "host": None}, {"id": "3", "name": "Weir", "host": None, "cli": {"port": 22}},
        {"id": "4", "name": "Sluice", "host": None, "url": "https://10.1.1.1", "login": {"label": "x"}}])
    assert H.pick("loom", "ada", admin=False, look=True) == {"id": "h1"}
    for name, look, says in (("loom", False, "use that name"), ("Lathe", True, "Yours are “box-7”"), ("Kiln", True, "Nothing is set up to sign in"),
                             ("Weir", True, "“say”: a line that looks"), ("Sluice", True, "like GET /api/status")):
        with pytest.raises(H.HostError, match=says):
            H.pick(name, "ada", admin=False, look=look)


# ── the question that goes with an answer (`B2915`) ──────────────────────────

def test_an_answer_that_is_not_the_whole_of_it_says_what_to_ask_next(world, monkeypatch):  # noqa: F811
    from src.agent_tools import hosts_tools as HT
    monkeypatch.setattr(H, "pick", lambda name, *a, **k: {"name": name, "id": "h1"})
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    monkeypatch.setattr(H, "may_use", lambda owner: True)
    said = {"disk": "Filesystem Type Size Use%\ntank  zfs  58T  82%", "backups": "no backup runs are known on this machine: no Proxmox",
            "disks": "NAME SIZE TYPE FSTYPE\nsda 20G disk ext4\nsda1 20G part\nnvme0n1 1T disk"}

    async def answers(host, verb, arg="", **kw):
        return {"error": "“smart” needs a disk's name under /dev, like sda or nvme0n1."} if verb == "smart" and not arg else {"output": said.get(verb, "fine")}
    monkeypatch.setattr(H, "diagnose", answers)
    monkeypatch.setattr(I, "entries", lambda *a, **k: [{"id": "1", "name": "Loft", "host": "loft"}, {"id": "2", "name": "Ledger", "host": "ledger", "inside": "1"},
                                                     {"id": "3", "name": "Alone", "host": "alone", "inside": None}])

    def ask(verb, host="ledger"):
        got = _run(HT.run_host({"action": "diagnose", "host": host, "verb": verb}, owner="ada"))
        return got.get("output") or got["error"]
    assert "healthy is `pools`" in ask("disk")
    assert "ask “Loft” `backups` too" in ask("backups") and "too" not in ask("backups", "alone")
    assert ask("smart").endswith("It has sda, nvme0n1: ask for each.")
    assert ask("memory").endswith("fine")
