# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2919`. What two small models wrote when the job was to add a firewall rule or a DNS
record: the maker's own example, with a stand-in where its key goes. The linked login goes
in by itself, so the stand-in is left out and nobody is asked for a key; what is sent may
stand after the path; and a curl line is answered with the step that does the same."""
from __future__ import annotations

import asyncio
import json

import pytest

from src import infra_plan as P
from src import infra_request as R
from src.agent_tools import hosts_tools as HT

FW = {"id": "1", "name": "Sluice", "at": "10.9.0.1", "address": "10.9.0.1", "url": "https://10.9.0.1"}


@pytest.mark.parametrize("name,value", [
    ("Authorization", "Bearer {api_key}"), ("X-API-Key", "{api-key}"), ("X-Auth-Token", "<your token>"),
    ("Authorization", "Bearer YOUR_API_KEY"), ("authorization", "Basic [base64 key]")])
def test_a_stand_in_for_a_login_is_left_out(name, value):
    raw, left = R.meant({"request": "POST /api/x", "headers": {name: value, "Accept": "application/json"}})
    assert left and R.parse(raw) == {"method": "POST", "path": "/api/x", "headers": {"Accept": "application/json"}}


@pytest.mark.parametrize("value", ["Bearer {secret}", "PVEAPIToken={user}={secret}", "Token {csrf}", "Basic YWRhOmtleQ=="])
def test_what_fills_itself_or_was_written_out_stays(value):
    raw, left = R.meant({"request": "GET /x", "headers": {"Authorization": value}}, known={"csrf"})
    assert not left and raw["headers"] == {"Authorization": value}


def test_a_value_that_is_no_login_is_still_asked_for():
    with pytest.raises(P.PlanRefused, match="uses {zone}, which no step"):
        P.parse({"title": "x", "steps": [{"on": "Sluice", "request": "POST /api/x", "headers": {"X-Zone": "{zone}"}}]})


def test_what_is_sent_may_stand_after_the_path():
    raw, _ = R.meant('PATCH /api/v1/zones/a.example. {"rrsets": [{"name": "w.a.example."}]}')
    assert R.parse(raw) == {"method": "PATCH", "path": "/api/v1/zones/a.example.", "body": {"rrsets": [{"name": "w.a.example."}]}}
    with pytest.raises(R.RequestRefused, match="no spaces"):
        R.parse(R.meant("POST /api/x {not json")[0])
    both, _ = R.meant({"request": 'POST /x {"a": 1}', "body": {"b": 2}})
    with pytest.raises(R.RequestRefused):       # two bodies: it is not guessed which
        R.parse(both)


def test_the_plan_says_whose_login_goes_in_and_needs_one():
    plan = P.parse({"title": "x", "steps": [{"on": "Sluice", "do": "curl -s https://10.9.0.1/api/x", "request": "POST /api/x",
                                             "headers": {"Authorization": "Bearer {api_key}"}, "body": {"a": 1}}]})
    assert plan["steps"][0]["request"] == {"method": "POST", "path": "/api/x", "body": {"a": 1}} and plan["steps"][0]["by_login"]
    with pytest.raises(P.PlanRefused, match="no login is linked"):
        P.fit(plan, [{**FW, "inside": None, "links": [], "login": None}])


def test_curl_is_answered_with_the_step_that_does_it():
    curl = """curl -s -k -X PATCH 'https://10.9.0.1/api/v1/zones/a.example.?x=1' -H 'Content-Type: application/json' -H 'X-API-Key: {api-key}' -d '{"rrsets": []}'"""
    assert R.from_curl(curl, FW) == {"request": "PATCH /api/v1/zones/a.example.?x=1", "body": {"rrsets": []}}
    assert R.from_curl("curl https://10.9.0.1/a", FW) == {"request": "GET /a"}
    assert "Write that step as " + json.dumps({"on": "Sluice", "request": "GET /a"}) in P._no_commands(FW, "Step 1", "curl https://10.9.0.1/a")
    for other in ("curl https://elsewhere.example/a", "wget https://10.9.0.1/a", "curl 'unclosed", "curl", ""):
        assert R.from_curl(other, FW) is None
    assert "no way into it" in P._no_commands(FW, "Step 1", "curl https://elsewhere.example/a")


@pytest.fixture
def one(monkeypatch):
    from src import hosts as H
    asked = []

    async def diagnose(host, verb, arg=""):
        asked.append((verb, arg))
        return {"failed": {"output": "nginx.service failed"}, "certificates": {"output": "443 CN=a.example expires 2027-01-03"}, "containers": {"output": ""},
                "pools": {"output": "pool: tank"}}.get(verb) or {"error": f"“{verb}” needs a name."}

    monkeypatch.setattr(H, "may_use", lambda owner: True)
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    monkeypatch.setattr(H, "pick", lambda name, owner, **kw: {"id": "1", "name": "loom"})
    monkeypatch.setattr(H, "diagnose", diagnose)
    return asked


def ask(**kw):
    return asyncio.run(HT.run_host({"action": "diagnose", "host": "loom", **kw}, owner="ada"))


def test_a_question_that_named_nothing_is_told_what_there_is(one):
    assert "What failed there (`failed`):\nnginx.service failed" in ask(verb="service")["error"]
    assert "2027-01-03" in ask(verb="certificate")["error"]
    assert ask(verb="container")["error"].endswith("needs a name."), "nothing there is not listed as something"
    one.clear()
    assert "tank" in ask(verb="pools", arg="tank")["output"] and one[0] == ("pools", ""), "a word it has no use for is no reason to say nothing"


def test_a_guest_asked_about_itself_as_a_guest_is_sent_to_what_runs_it(one, monkeypatch):
    from src import hosts as H

    async def diagnose(host, verb, arg=""):
        return {"output": "qm is not installed on this machine", "exit_code": 127}
    monkeypatch.setattr(H, "diagnose", diagnose)
    monkeypatch.setattr(HT, "_what_it_runs_in", lambda *a: "Kiln")
    assert "changed on “Kiln”" in ask(verb="proxmox")["output"] and "Kiln" not in ask(verb="disk")["output"]


def test_each_with_one_name_is_a_plain_plan_and_with_lines_is_shown_the_shape(monkeypatch):
    plan = P.parse({"title": "Room", "each": ["Loom"], "steps": [{"do": "true"}]})
    assert "each" not in plan and plan["title"] == "Room" and plan["steps"] == [{"on": "Loom", "do": "true"}]
    monkeypatch.setattr(P, "_map", lambda db, owner, agent: [{"id": "2", "name": "Weir", "cli": {"port": 22}}])
    monkeypatch.setattr(P, "_db", lambda work: work(None))
    said = P.early({"action": "change", "each": ["on Weir", "do interface Gi1/0/7", "do switchport access vlan 20"]}, "ada")
    assert '"on": "Weir", "type": ["the line"]' in said


@pytest.mark.parametrize("kind, raw", [
    ("", {"request": "GET /api/x", "headers": {"X-HTTP-Method-Override": "DELETE"}}), ("", {"request": "GET /reboot"}), ("", {"request": "GET /cm?cmnd=Power%20off"}),
    ("", {"request": 'GET /api/x {"a": 1}'}), ("", {"request": 'POST /api/x {"a": 1}'}),
    ("arista", {"request": 'POST /command-api {"method": "runCmds", "params": {"cmds": ["show version", "reload now"]}}'}),
    ("arista", {"request": 'POST /command-api {"method": "runCmds", "params": {"cmds": ["show version ; reload"]}}'}),
    ("palo alto", {"request": "GET /api/?type=config&action=delete&xpath=/x"}), ("palo alto", {"request": "GET /api/?type=op&type=config&action=set"}),
    ("synology", {"request": "GET /webapi/entry.cgi?api=SYNO.Core.System&method=reboot"}), ("mikrotik", {"request": "POST /rest/system/reboot {}"}),
    ("zabbix", {"request": 'POST /api_jsonrpc.php [{"method": "host.get"}, {"method": "host.delete"}]'}), ("kea", {"request": 'POST / {"command": "config-set"}'}),
    ("opnsense", {"request": "POST /api/firewall/filter/del_rule/x"})])
def test_what_is_read_for_its_meaning_is_still_no_look_when_it_acts(kind, raw):
    """The request is judged as it is sent, once it was read for what it means."""
    from src import infra_gear as G
    try:
        req = R.parse(R.meant(raw)[0])
    except R.RequestRefused:
        return
    assert not G.only_looks({"name": "X", "kind": kind, "notes": kind, "url": "https://x"}, req)
