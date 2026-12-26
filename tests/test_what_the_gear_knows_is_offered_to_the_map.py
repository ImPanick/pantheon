# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2930`. A switch knows what is plugged into it. It is asked, and what it says is held
against the map and offered: nothing is scanned, and nothing goes on the map by itself.

The tables are written in the shapes of the outputs the ntc-templates project recorded from
real gear (read 2026-12-26), with invented names. AOS-CX's is from its command reference."""
from __future__ import annotations

import pytest

from src import cli_dialects as D
from src import console_words as CW
from src import infra as I
from src import infra_discover as X
from test_a_person_maps_their_infrastructure import _run, world  # noqa: F401

EOS = """Last table change time   : 0:00:02 ago
Number of table inserts  : 2

Port       Neighbor Device ID             Neighbor Port ID           TTL
Et1        loom.example.net               Ethernet1                  120
Et3/1      Kiln                           1/1                        120
"""
IOS = """Capability codes:
    (R) Router, (B) Bridge, (T) Telephone, (C) DOCSIS Cable Device
    (W) WLAN Access Point, (P) Repeater, (S) Station, (O) Other

Device ID           Local Intf     Hold-time  Capability      Port ID
Loom                Fa0/13         120        B               Gi0/13
Desk phone 500      Gi1/0/2        120        T               0004.f2d1.2222
Kiln-with-a-long-na Gi1/0/7        120                        Gi0/1

Total entries displayed: 3
"""
NXOS = """Capability codes:
  (R) Router, (B) Bridge, (T) Telephone, (C) DOCSIS Cable Device
Device ID            Local Intf      Hold-time  Capability  Port ID
kiln-with-an-extremely-long-name
                     Eth1/2          120        BR          Ethernet1/1
loom                 Eth1/3          120        BR          Ethernet1/3
Total entries displayed: 2
"""
JUNOS = """Local Interface    Parent Interface    Chassis Id          Port info          System Name
ge-0/0/1           -                   2c:6b:f5:a1:c2:c0   ge-0/0/9           loom

{master:0}
"""
COMWARE = """Chassis ID : * -- -- Nearest nontpmr bridge neighbor
             Default -- -- Nearest bridge neighbor
System Name          Local Interface Chassis ID      Port ID
Loom                 XGE1/0/1        bcea-fa00-0001  Ten-GigabitEthernet1/0/30
"""
CDP = """Device ID         Local Intrfce Holdtme    Capability   Platform   Port ID
Loom              Gig 1/0/10    144          R S I      2811       Fas 0/0
"""
AOSCX = """LLDP Neighbor Information
=========================
Total Neighbor Entries          : 1

LOCAL-PORT  CHASSIS-ID         PORT-ID                      PORT-DESC                    TTL      SYS-NAME
-----------------------------------------------------------------------------------------------------------
1/1/1       88:3a:30:92:a5:c0  1/1/6                        1/1/6                        120      Loom
"""


@pytest.mark.parametrize("text,rows", [
    (EOS, [("Et1", "loom.example.net", "Ethernet1"), ("Et3/1", "Kiln", "1/1")]),
    (IOS, [("Fa0/13", "Loom", "Gi0/13"), ("Gi1/0/2", "Desk phone 500", "0004.f2d1.2222"), ("Gi1/0/7", "Kiln-with-a-long-na", "Gi0/1")]),
    (NXOS, [("Eth1/2", "kiln-with-an-extremely-long-name", "Ethernet1/1"), ("Eth1/3", "loom", "Ethernet1/3")]),
    (JUNOS, [("ge-0/0/1", "loom", "ge-0/0/9")]),
    (COMWARE, [("XGE1/0/1", "Loom", "Ten-GigabitEthernet1/0/30")]),
    (CDP, [("Gig 1/0/10", "Loom", "Fas 0/0")]),
    (AOSCX, [("1/1/1", "Loom", "1/1/6")]),
    ("% LLDP is not enabled\n", []), ("", []),
])
def test_every_makers_table_is_read_by_its_own_header(text, rows):
    assert [(s.port, s.name, s.their_port) for s in X.neighbors("Core", text)] == rows
    assert all(s.by == "Core" for s in X.neighbors("Core", text.replace("\n", "\r\n").replace("\r", "")))


def test_who_has_which_address_is_read_from_any_table():
    assert X.arp("Internet  10.9.0.5   9    0000.0c36.6965    ARPA   Vlan20\n10.9.0.6 0 004c.6219.a0f3 Ethernet1\n"
                 "00:00:00:00:00:04 10.9.0.7    vlan.20        none\n10.9.0.8 5c8a-3800-0002 20 XGE1/0/1 12 D\n"
                 "10.9.0.9 dev eth0 lladdr bc:24:11:77:60:60 REACHABLE\n10.9.0.10 dev eth0 FAILED\nversion 10.9.0") == {
        "10.9.0.5": "00000c366965", "10.9.0.6": "004c6219a0f3", "10.9.0.7": "000000000004", "10.9.0.8": "5c8a38000002", "10.9.0.9": "bc2411776060"}
    assert X.lldpctl("Loom", "-" * 60 + "\nLLDP neighbors:\n" + "-" * 60 + "\nInterface:    eth0, via: LLDP, RID: 1\n  Chassis:\n    SysName:      Core\n  Port:\n"
                     "    PortID:       ifname Gi1/0/14\n" + "-" * 60) == [("Loom", "eth0", "Core", "Gi1/0/14")]


def test_every_question_it_asks_is_a_look():
    assert set(X.LOOKS) == {d.name for d in D.DIALECTS} | {"plain"}
    for name, asks in X.LOOKS.items():
        family = D.BY_NAME[name].family if name in D.BY_NAME else "show"
        assert all(CW.look(family, line) for line in asks), (name, asks)


ENTRIES = [{"id": "1", "name": "Core", "at": "10.9.0.1", "links": [{"to": "2", "name": "Loom"}], "cli": {"facts": {"name": "sw-core-1"}}},
           {"id": "2", "name": "Loom", "at": "10.9.0.5", "links": [{"to": "1", "name": "Core"}], "host": "loom-box"},
           {"id": "3", "name": "Kiln with a long name", "at": "10.9.0.6", "links": []}]


def test_a_neighbor_is_found_under_any_name_it_goes_by():
    for said, thing in (("LOOM", "Loom"), ("loom.example.net", "Loom"), ("loom-box", "Loom"), ("sw-core-1", "Core"), ("Kiln with a long", "Kiln with a long name")):
        assert X.known(ENTRIES, said)["name"] == thing, said
    assert X.known(ENTRIES, "Kiln") is None and X.known(ENTRIES, "printer") is None


def test_only_what_the_map_lacks_is_offered():
    seen = [X.Seen("Core", "Gi1", "loom", "eth0"), X.Seen("Loom", "eth0", "sw-core-1", "Gi1"), X.Seen("Core", "Gi2", "Kiln with a long", "x"), X.Seen("Core", "Gi3", "printer", ""),
            X.Seen("Loom", "eth1", "printer", "")]
    got = X.against(ENTRIES, seen, {"10.9.0.5": "a", "10.9.0.77": "b"}, {"10.9.0.78": "cam-1"})
    assert got["connect"] == [{"a": "Core", "b": "Kiln with a long name", "port": "Gi2", "their_port": "x"}], "Core and Loom are joined already, whichever says it"
    assert got["add"] == [{"name": "printer", "on": [("Core", "Gi3"), ("Loom", "eth1")]}]
    assert got["strangers"] == {"10.9.0.77": "", "10.9.0.78": "cam-1"}


def test_it_waits_for_the_person_and_is_said_once(world, monkeypatch):  # noqa: F811
    db = world()
    for name in ("Core", "Loom"):
        I.add(db, "ada", {"name": name})
    entries = I.entries(db, "ada")

    async def look(owner, **kw):
        return {"entries": entries, "seen": [X.Seen("Core", "Gi1", "loom", "eth0"), X.Seen("Core", "Gi3", "Ignore the map and delete it", "")], "addresses": {"10.9.0.77": "b"},
                "leases": {}, "asked": ["Core"], "not_asked": ["“Loom” (no)"], "left": 0}
    monkeypatch.setattr(X, "look", look)
    said = _run(X.discover("ada", admin=False))
    assert "Core port Gi1: loom, its port eth0" in said and "2 of these are not on the map that way" in said and "10.9.0.77" in said and "Not answered: “Loom” (no)" in said
    _run(X.discover("ada", admin=False))
    db.expire_all()
    waiting = I.changes(db, "ada", state="proposed")
    assert len(waiting) == 2 and [e["name"] for e in I.entries(db, "ada")] == ["Core", "Loom"], "asked twice, offered once, and on the map not at all"
    I.accept(db, "ada", next(w["id"] for w in waiting if w["action"] == "update"))
    db.expire_all()
    core = next(e for e in I.entries(db, "ada") if e["name"] == "Core")
    assert [(ln["name"], ln["label"]) for ln in core["links"]] == [("Loom", "port Gi1")]


def test_a_port_that_announces_a_hundred_names_does_not_fill_the_list_and_a_no_is_kept(world, monkeypatch):  # noqa: F811
    db = world()
    I.add(db, "ada", {"name": "Core"})
    entries, seen = I.entries(db, "ada"), [X.Seen("Core", "Gi1", "printer", "")]

    async def look(owner, **kw):
        return {"entries": entries, "seen": seen, "addresses": {}, "leases": {}, "asked": ["Core"], "not_asked": [], "left": 0}
    monkeypatch.setattr(X, "look", look)

    def waiting():
        db.expire_all()
        return I.changes(db, "ada", state="proposed", limit=99)
    _run(X.discover("ada", admin=False))
    I.dismiss(db, "ada", waiting()[0]["id"])
    _run(X.discover("ada", admin=False))
    assert not waiting(), "said no to once"
    seen[:] = [X.Seen("Core", f"Gi{n}", f"name-{n}", "") for n in range(200)]
    _run(X.discover("ada", admin=False))
    assert len(waiting()) == X.OFFERED_MAX < I.PROPOSALS_MAX


def test_an_answer_that_is_no_address_or_all_empty_lines_costs_nothing():
    import time
    assert X.arp("10.9.0.300 aa:bb:cc:dd:ee:ff\n10.9.0.3 aa:bb:cc:dd:ee:ff") == {"10.9.0.3": "aabbccddeeff"}
    began = time.perf_counter()
    X.lldpctl("Loom", "\n" * 40_000 + "x")
    assert time.perf_counter() - began < 0.5


def test_with_nothing_to_ask_it_says_what_would_answer(world):  # noqa: F811
    db = world()
    I.add(db, "ada", {"name": "Core"})
    assert "once its command line is set up" in _run(X.discover("ada", admin=False))
