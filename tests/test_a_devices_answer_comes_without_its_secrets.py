# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a device prints of itself, a configuration, an API's answer or a log, reaches the
model without the hashes, community strings and keys in it, and still says what it is
read for. And reading it takes a moment, whatever it is made of."""
from __future__ import annotations

import asyncio
import json
import time

import pytest

from src import device_secrets as D
from src import host_runner
from src import hosts as H
from src import infra_request as R

IOS = """hostname core-1
enable secret 5 $1$abcd$HUSHhush1
username ada privilege 15 password 7 HUSH0822455D
snmp-server community HUSHpublic RO
snmp-server host 192.0.2.9 version 2c HUSHtrap
tacacs-server key 7 HUSH1234ABCD
interface Vlan10
 ip address 192.0.2.1 255.255.255.0
 ip ospf message-digest-key 1 md5 7 HUSH99
"""
JUNOS = 'system {\n    root-authentication {\n        encrypted-password "$6$HUSHsalt$HUSHhash"; ## SECRET-DATA\n    }\n}\nsnmp {\n    community HUSHcomm {\n        authorization read-only;\n    }\n}\n'
FORTI = 'config system admin\n    edit "admin"\n        set accprofile "super_admin"\n        set password ENC HUSHabcdef==\n    next\nend\n'
EVERY = [
    IOS, JUNOS, FORTI,
    json.dumps({"result": [{"output": IOS}]}),
    json.dumps({"result": [{"cmds": {"hostname core-1": None, "enable secret sha512 $6$HUSH$HUSHhash": None, "snmp-server community HUSHone ro": None, "snmp-server community HUSHtwo ro": None}}]}),
    json.dumps({"ins_api": {"outputs": {"output": {"body": IOS, "code": "200"}}}}),
    json.dumps({"Cisco-IOS-XE-snmp:snmp-server": {"community-config": [{"name": "HUSHcomm", "permission": "ro"}]}}),
    json.dumps({"interface": "wg0", "preshared-key": "HUSHpsk", "x_authkey": "HUSHauth", "Env": ["db_password=HUSHenv", "TZ=UTC"], "cmd": ["app", "--token HUSHtok"]}),
    '<response status="success"><result><users><entry name="ada"><phash>$5$HUSH$HUSHhash</phash></entry></users><snmp><snmp-community-string>HUSHcomm</snmp-community-string></snmp>'
    '<key>HUSHkey</key><psk>HUSHpsk</psk></result></response>',
    '{"name":"a","password":"HUSHone"}\n{"name":"b","api_key":"HUSHtwo"}\n',
    '{"rows":[{"name":"a","psksecret":"HUSHone"},{"name":"b","password":"HUSHtw',         # cut off at what is read of an answer
]


@pytest.mark.parametrize("body", EVERY)
def test_no_secret_of_a_device_is_in_what_is_read_of_it(body):
    for got in (R.answered(body, []), R.shown(body, []), R.answered(body, [], find="a")):
        assert "HUSH" not in got and got


def test_what_it_is_read_for_is_still_there():
    got = R.answered(IOS, [])
    assert all(w in got for w in ("hostname core-1", "username ada privilege 15", "interface Vlan10", "ip address 192.0.2.1 255.255.255.0"))
    lines = json.loads(R.shown(EVERY[4], []))["result"][0]["cmds"]
    assert len(lines) == 4
    log = "Dec 24 03:12:07 rack-1 sshd[88]: Failed password for ada from 192.0.2.7 port 50122 ssh2\n" * 2
    assert R.answered(log, []) == log and D.shown(log) == log
    routes = {"prefix": "192.0.2.0/24", "community": "65001:100 65001:200", "communities": ["65001:100", "no-export"]}
    assert json.loads(R.answered(json.dumps(routes), [])) == routes
    text = {"id": "5f2b8c0e9d1e4a0012ab34cd", "description": "password policy", "sha256": "0f" * 32}
    assert json.loads(R.answered(json.dumps(text), [])) == text


def test_a_list_of_communities_is_told_by_what_was_asked():
    body = json.dumps([{".id": "*1", "name": "HUSHpub", "addresses": "192.0.2.0/24"}])
    got = R.answered(body, [], path="/rest/snmp/community?.proplist=name")
    assert "HUSH" not in got and "192.0.2.0/24" in got
    assert "HUSHpub" in R.answered(body, [], path="/rest/interface")


def test_a_machines_own_answer_is_without_them_too(monkeypatch):
    said = ("Dec 24 03:12:07 rack-1 app[1]: connecting with DB_PASSWORD=HUSHone and https://192.0.2.4/x?token=HUSHtwo&page=2\n"
            "  88 /usr/bin/backup --password HUSHthree --repo /srv\nAuthorization: Bearer HUSHfourfourfour\nFailed password for ada from 192.0.2.7\n")

    async def fake(host, verb, arg=""):
        return {"exit_code": 0, "output": said, "stderr": "secret=HUSHfive"}
    monkeypatch.setattr(host_runner, "run", fake)
    got = asyncio.run(H.diagnose({"id": "a", "name": "rack-1", "backend": "runner", "local": True}, "journal", "app"))
    assert "HUSH" not in got["output"] + got["stderr"]
    assert "Failed password for ada from 192.0.2.7" in got["output"] and "&page=2" in got["output"] and "--repo /srv" in got["output"]


@pytest.mark.parametrize("piece", ["<", "<script ", "<a ", "PASS", "password ", " password=", "a-", "\"a", "\"password\":\"", "-----BEGIN PRIVATE KEY-----", "$1$", "community : ", " \t", "key\n"])
def test_an_answer_of_any_making_is_read_in_a_moment(piece):
    body = "x\n" + piece * (R.ANSWER_MAX // len(piece))
    began = time.perf_counter()
    R.answered(body, ["zzz"])
    R.shown(json.dumps([body]), ["zzz"])
    assert time.perf_counter() - began < 3


def test_what_an_approved_change_prints_comes_without_them_too(monkeypatch):
    from src import infra_plan
    from src.agent_tools import hosts_tools

    async def change(host, command, **kw):
        return {"exit_code": 0, "output": "made user app with DB_PASSWORD=HUSHone\nready", "stderr": ""}
    monkeypatch.setattr(H, "change", change)
    monkeypatch.setattr(H, "pick", lambda name, owner, admin=False: {"id": "a", "name": "rack-1", "backend": "runner"})
    monkeypatch.setattr(hosts_tools, "_audit", lambda *a, **k: None)
    fixed = asyncio.run(hosts_tools._run_fix({"id": "a", "name": "rack-1", "backend": "runner"}, {"steps": ["make-user"], "found": "x", "why": "x"},
                                             owner="ada", admin=True, agent_id=None))
    assert "HUSH" not in fixed["output"] and "ready" in fixed["output"]
    run = infra_plan._Run.__new__(infra_plan._Run)
    run.owner, run.admin, run.agent, run.at, run.names, run.saved, run.secret = "ada", True, None, {}, set(), {}, set()
    monkeypatch.setattr(run, "_off_the_drawing", lambda act, filled: None)
    step = asyncio.run(run._command({"do": "make-user", "machine": {"host": "rack-1"}}, ""))
    assert step["ok"] and "HUSH" not in step["said"] and "ready" in step["said"]


def test_a_console_line_that_only_speaks_of_one_is_read_in_a_moment():
    from src.console_words import hide_secrets
    began = time.perf_counter()
    hide_secrets("password" + " " * 60_000)
    assert time.perf_counter() - began < 2
    assert "HUSH" not in hide_secrets("enable password 7 HUSH1\npassword: HUSH2\nsecret   =   HUSH3")
