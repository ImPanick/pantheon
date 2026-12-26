# SPDX-License-Identifier: AGPL-3.0-or-later
"""`read` is asked for nobody's yes, so a request passes it only where whoever answers,
the maker's web server included, would read it as the look it was held to be."""
from __future__ import annotations

import pytest

from src import infra_gear as G
from src import infra_request as R


def _thing(notes="", kind="", name="Quarry", title=""):
    seen = {"said": f"answers, titled “{title}”"} if title else None
    return {"name": name, "notes": notes, "kind": kind, "shown_kind": "", "url": "https://192.0.2.1", "seen": seen}


@pytest.mark.parametrize("notes,ask", [
    # one name, read as another by what answers
    ("Palo Alto", "GET /api/?type=config&action=get&+action=delete&xpath=/x"), ("Palo Alto", "GET /api/?type=config&action=get&action%00=delete&xpath=/x"),
    ("Palo Alto", "GET /api/?type=config&action=get&action[]=delete&xpath=/x"), ("Palo Alto", "GET /api/?type=config&action=get&Action=delete&xpath=/x"),
    ("Palo Alto", {"request": "POST /api/", "form": True, "body": {"type": "config", "action": "get", " action": "delete"}}),
    ("Synology NAS", "GET /webapi/entry.cgi?api=SYNO.Core.System&method=info&method%00=reboot"),
    # one path, read as another
    ("Palo Alto", "GET /restapi/../api/?type=config&action=delete&xpath=/x"), ("Palo Alto", "GET /restapi/%2e%2e/api/?type=config&action=delete"),
    ("Palo Alto", "GET /%61pi/?type=user-id&cmd=%3Cuid-message%3E"), ("Juniper Junos", "GET /rpc/get-x/../request-reboot"),
    ("Juniper Junos", "GET /rpc/get-x/..%2frequest-reboot"), ("MikroTik", "GET /rest/../reboot"), ("anything", "GET /status/..;/reboot"),
    ("anything", "GET /status?x=1#&action=reboot"),
    # more than one thing said, and the rest not looked at
    ("Palo Alto", "GET /api/?type=op&cmd=%3Cshow%3E%3Cclock/%3E%3C/show%3E%3Cclear%3E%3Csession/%3E%3C/clear%3E"),
    ("Juniper Junos", {"request": "POST /rpc", "body": "<get-a></get-a><request-reboot/></get-a>"}),
    ("VyOS", {"request": "POST /show", "body": {"op": "show", "path": ["version", "; reboot"]}}),
    ("VyOS", {"request": "POST /show", "body": {"op": "show", "path": "version"}}),
    # a lookup that writes
    ("Technitium DNS", "GET /api/dnsClient/resolve?server=192.0.2.9&domain=a.example&type=A&import=true"),
    ("Technitium DNS", "GET /api/dnsClient/resolve?domain=a.example&import=false&Import=true"),
    ("Technitium DNS", {"request": "POST /api/dnsClient/resolve", "form": True, "body": {"domain": "a.example", "import": True}}),
    # shapes nobody sends
    ("Arista EOS", {"request": "POST /command-api", "body": [{"method": "runCmds"}]}), ("MikroTik", {"request": "POST /rest/ping", "body": {"address": "192.0.2.1", "count": "²"}}),
])
def test_what_is_read_two_ways_is_not_a_look(notes, ask):
    assert G.only_looks(_thing(notes), R.parse(ask)) is False


@pytest.mark.parametrize("notes", ["", "runs in Docker", "a VM on Proxmox", "behind nginx", "on k3s", "Pi-hole", "Grafana"])
@pytest.mark.parametrize("ask", [
    "GET /api/reboot", "GET /reboot.cgi", "GET /cgi-bin/system_reboot.cgi", "GET /api/rebootNow", "GET /api/reboot/now", "GET /service/restart/unbound", "GET /rules/delete/12",
    "GET /x?action=delete", "GET /x?a=1;action=delete", "GET /admin/api.php?disable=300", "GET /x?reboot", "GET /cm?cmnd=Power%20off", "GET /cm?cmnd=Power%201", "GET /relay/0?turn=on",
    "GET /rpc/Switch.Set?id=0", "GET /rpc/Switch.Toggle?id=0", "GET /outlet?outlet=off"])
def test_where_a_thing_runs_does_not_make_what_it_is_asked_a_look(notes, ask):
    assert G.only_looks(_thing(notes), R.parse(ask)) is False


@pytest.mark.parametrize("ask", [
    "GET /api/service/restart/status", "GET /api/backup/restore/history?limit=5", "GET /api/osd/safe_to_destroy?ids=4", "GET /api/v1/restorePoints", "GET /index.php", "GET /rpc/Switch.GetStatus?id=0",
    "GET /cm?cmnd=Status%200", "GET /x?reset=false", "GET /api/v1/rules?start=0&type=A", "GET /api/settings.json", "GET /api/removed-items"])
def test_what_only_asks_still_is_one(ask):
    assert G.only_looks(_thing("anything"), R.parse(ask)) is True


def test_a_thing_two_makers_are_named_for_is_asked_what_only_looks_on_both():
    delete = R.parse("GET /api/?type=config&action=delete&xpath=/x")
    for place in ({"notes": "Kept in NetBox. Palo Alto 440"}, {"notes": "Palo Alto 440, kept in NetBox"}, {"kind": "Palo Alto", "notes": "in NetBox"}, {"kind": "Docker", "notes": "Palo Alto"},
                  {"title": "NetBox and Palo Alto"}):
        assert G.only_looks(_thing(**place), delete) is False, place
    assert G.only_looks(_thing(kind="Palo Alto", notes="in NetBox"), R.parse("GET /api/?type=config&action=get&xpath=/x")) is True


@pytest.mark.parametrize("notes,ask", [("Proxmox", "GET /api2/json/nodes/a1/apt/update"), ("pfSense", "GET /api/v2/firewall/apply"), ("VyOS", {"request": "POST /show", "body": {"op": "show", "path": ["interfaces", "eth0"]}}),
                                       ("Palo Alto", "GET /api/?type=op&cmd=%3Cshow%3E%3Csystem%3E%3Cinfo/%3E%3C/system%3E%3C/show%3E"),
                                       ("Juniper Junos", {"request": "POST /rpc", "body": "<get-config><source><running/></source></get-config> <get-alarm-information/>"}),
                                       ("Technitium DNS", "GET /api/dnsClient/resolve?server=this-server&domain=a.example&type=A&import=false"), ("MikroTik", "GET /rest/system/package/update")])
def test_what_its_maker_reads_with_is_a_look(notes, ask):
    assert G.only_looks(_thing(notes), R.parse(ask)) is True


@pytest.mark.parametrize("name", ["X-Original-URL", "x-rewrite-url", "X-HTTP-Method-Override"])
def test_no_header_makes_it_another_request(name):
    with pytest.raises(R.RequestRefused):
        R.parse({"request": "GET /", "headers": {name: "/api/reboot"}})
