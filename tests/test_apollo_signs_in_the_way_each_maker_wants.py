# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2904` — a thing on the map is asked the way its maker wants, and `read` can't
be talked into changing it.

The owner, 2026-12-25: *"Give Apollo ALL of the tools and skills necessary for full
DcOps/NetOps"*. **Measured before this file:** a request was signed with Bearer or
HTTP Basic whatever stood at the address, so most makers' own APIs answered 401
unless the model knew and wrote their sign-in itself; and any GET passed `read`,
though on some gear a GET deletes, commits or reboots.

Driven: a real HTTPS server that answers as each maker documents, the real vault,
map and tool. What it can't show is a maker that differs from its own documents.
"""
from __future__ import annotations

import base64
import hashlib
import http.server
import json
import ssl
import subprocess
import threading
from urllib.parse import parse_qsl

import pytest

from src import infra as I
from src import infra_gear as G
from src import infra_plan as P
from src import infra_request as R
from src import vault as V
from src.agent_tools import infra_tools as T
from test_a_person_maps_their_infrastructure import _run, web, world  # noqa: F401  (fixtures)
from test_apollo_carries_out_a_plan_on_the_infrastructure import EDGE, SECRET

GAVE = "the-session-the-stand-in-gave"
KEY = "a-key-that-opens-nothing/a+b="
BASIC = "Basic " + base64.b64encode(f"ops:{SECRET}".encode()).decode()


class _Gear(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _go(self):
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self.server.asked.append({"line": f"{self.command} {self.path}", "heads": {k.lower(): v for k, v in self.headers.items()}, "body": body})
        said, heads = self.server.says(self.command, self.path, body)
        data = said if isinstance(said, bytes) else json.dumps(said).encode()
        self.send_response(200)
        for k, v in (("Content-Type", "application/json"), ("Content-Length", str(len(data))), *heads.items()):
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(data)

    do_GET = do_POST = do_DELETE = do_PUT = do_PATCH = do_HEAD = _go

    def log_message(self, *a):
        pass


@pytest.fixture()
def gear(world, monkeypatch, tmp_path):  # noqa: F811
    """`gear(notes, kind)` puts one thing on the map with a login of that kind."""
    never = tuple(c for c in I.NEVER_CIDRS if c != "127.0.0.0/8") + ("127.0.0.0/16",)
    monkeypatch.setattr(I, "NEVER_CIDRS", never)
    from src import infra_check as IC
    from src.agent_tools import hosts_tools as HT
    monkeypatch.setattr(IC, "NEVER", {"name": "loopback", "cidrs": list(never)})
    import src.tool_security as TS
    monkeypatch.setattr(TS, "blocked_tools_for_owner", lambda owner, **kw: set())
    monkeypatch.setattr(HT, "_admin", lambda owner: False)
    crt, key = tmp_path / "c.pem", tmp_path / "k.pem"
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out", str(crt),
                    "-days", "2", "-subj", "/CN=gear"], check=True, capture_output=True)
    server = http.server.ThreadingHTTPServer((EDGE, 0), _Gear)
    server.asked, server.says = [], lambda *a: ({"ok": 1}, {})
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(crt, key)
    server.socket = ctx.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    db, url, pem = world(), f"https://{EDGE}:{server.server_address[1]}", crt.read_text()

    def put(notes, kind="login"):
        item = V.create(db, "ada", {"label": "Its login", "kind": kind, "username": "ops", "secret": KEY if kind == "key" else SECRET, "addresses": [url], "use": "allowed"})["id"]
        from core.database import VaultItem
        sha = hashlib.sha256(ssl.PEM_cert_to_DER_cert(pem)).hexdigest().upper()
        db.query(VaultItem).filter(VaultItem.id == item).one().pins = json.dumps({url: {"pem": pem, "sha256": sha}})
        db.commit()
        made, _ = I.add(db, "ada", {"name": "Quarry", "address": url, "notes": notes})
        I.set_login(db, "ada", made, item)
        return server
    yield put
    server.shutdown()
    server.server_close()
    db.close()


def _read(**ask):
    return _run(T.run_infra(json.dumps({"action": "read", "name": "Quarry", **ask}), owner="ada", session_id="chat-1"))


def _change(**plan):
    text = json.dumps({"action": "change", "title": "x", **plan})
    return _run(T.run_infra(text, owner="ada", session_id="chat-1", shown=T.card_summary(text, "ada")))


# ── a key, or a name and a password, in the header it wants ──────────────────

@pytest.mark.parametrize("notes,kind,header,value", [
    ("some appliance", "login", "authorization", BASIC),
    ("some appliance", "key", "authorization", f"Bearer {KEY}"),
    ("Proxmox VE 9", "key", "authorization", f"PVEAPIToken=ops={KEY}"),
    ("Proxmox Backup Server", "key", "authorization", f"PBSAPIToken=ops:{KEY}"),
    ("OPNsense", "key", "authorization", "Basic " + base64.b64encode(f"ops:{KEY}".encode()).decode()),
    ("pfSense", "key", "x-api-key", KEY),
    ("Palo Alto firewall", "key", "x-pan-key", KEY),
    ("UniFi controller", "key", "x-api-key", KEY),
    ("Portainer", "key", "x-api-key", KEY),
    ("PowerDNS", "key", "x-api-key", KEY),
    ("NetBox", "key", "authorization", f"Token {KEY}"),
    ("XCP-ng with Xen Orchestra", "key", "cookie", f"authenticationToken={KEY}"),
    ("MikroTik router", "login", "authorization", BASIC),
])
def test_a_login_goes_where_the_maker_looks_for_it(gear, notes, kind, header, value):
    server = gear(notes, kind)
    path = "/api/?type=op&cmd=%3Cshow%3E%3C/show%3E" if "Palo" in notes else "/api/thing"
    out = _read(request=f"GET {path}")
    assert out["exit_code"] == 0, out
    assert len(server.asked) == 1 and server.asked[0]["heads"][header]== value
    assert SECRET not in out["output"] and KEY not in out["output"]


# ── a session: opened once, carried, ended, never seen ───────────────────────

SESSIONS = {
    "Proxmox VE": ("POST /api2/json/access/ticket", {"username": "ops@pam", "password": SECRET}, {"data": {"ticket": GAVE, "CSRFPreventionToken": "csrf-1"}},
                   {}, ("cookie", f"PVEAuthCookie={GAVE}"), None),
    "Proxmox Backup Server": ("POST /api2/json/access/ticket", {"username": "ops@pam", "password": SECRET},
                              {"data": {"ticket": GAVE, "CSRFPreventionToken": "csrf-1"}}, {}, ("cookie", f"PBSAuthCookie={GAVE}"), None),
    "vCenter": ("POST /api/session", None, GAVE, {}, ("vmware-api-session-id", GAVE), "DELETE /api/session"),
    "Aruba CX switch": ("POST /rest/v10.13/login", {"username": "ops", "password": SECRET}, {}, {"X-Csrf-Token": GAVE, "Set-Cookie": "id=c00kie; Path=/"},
                        ("x-csrf-token", GAVE), "POST /rest/v10.13/logout"),
    "Synology NAS": ("POST /webapi/entry.cgi", {"account": "ops", "passwd": SECRET, "method": "login"}, {"success": True, "data": {"sid": GAVE}}, {},
                     ("cookie", f"id={GAVE}"), "GET /webapi/entry.cgi?api=SYNO.API.Auth&version=6&method=logout"),
    "Ceph dashboard": ("POST /api/auth", {"username": "ops", "password": SECRET}, {"token": GAVE}, {}, ("authorization", f"Bearer {GAVE}"), "POST /api/auth/logout"),
    "Veeam Backup": ("POST /api/oauth2/token", {"grant_type": "password", "username": "ops", "password": SECRET}, {"access_token": GAVE}, {},
                     ("authorization", f"Bearer {GAVE}"), "POST /api/oauth2/logout"),
    "Technitium DNS": ("POST /api/user/login", {"user": "ops", "pass": SECRET}, {"status": "ok", "token": GAVE}, {}, ("authorization", f"Bearer {GAVE}"),
                       "POST /api/user/logout"),
    "Pi-hole": ("POST /api/auth", {"password": SECRET}, {"session": {"valid": True, "sid": GAVE}}, {}, ("x-ftl-sid", GAVE), "DELETE /api/auth"),
    "Nginx Proxy Manager": ("POST /api/tokens", {"identity": "ops", "secret": SECRET}, {"token": GAVE}, {}, ("authorization", f"Bearer {GAVE}"), None),
    "Portainer": ("POST /api/auth", {"Username": "ops", "Password": SECRET}, {"jwt": GAVE}, {}, ("authorization", f"Bearer {GAVE}"), None),
    "Omada controller": ("POST /openapi/authorize/token?grant_type=client_credentials",
                         {"omadacId": "0123456789abcdef0123456789abcdef", "client_id": "ops", "client_secret": SECRET},
                         {"errorCode": 0, "result": {"accessToken": GAVE}}, {}, ("authorization", f"AccessToken={GAVE}"), None),
}
LOOK = {"Synology NAS": "GET /webapi/entry.cgi?api=SYNO.Core.System&version=1&method=info", "Technitium DNS": "GET /api/zones/list",
        "Omada controller": "GET /openapi/v1/0123456789abcdef0123456789abcdef/sites?page=1&pageSize=20"}


@pytest.mark.parametrize("notes", SESSIONS)
def test_a_session_is_opened_carried_and_ended_and_no_model_sees_it(gear, notes):
    opens, sent, answer, heads, (header, value), ends = SESSIONS[notes]
    server = gear(notes)
    server.says = lambda method, path, body: (answer, heads) if f"{method} {path}" == opens else ({"you": GAVE, "rows": [1]}, {})
    look = LOOK.get(notes, "GET /api/thing")
    out = _read(request=look)
    assert out["exit_code"] == 0, out
    assert [a["line"] for a in server.asked] == [opens, look] + ([ends] if ends else [])
    first, asked = server.asked[0], server.asked[1]
    if sent is None:
        assert first["heads"]["authorization"] == BASIC
    else:
        got = json.loads(first["body"]) if first["body"][:1] == "{" else dict(parse_qsl(first["body"]))
        assert {k: got[k] for k in sent} == sent and "authorization" not in first["heads"]
    assert asked["heads"][header] == value and BASIC not in asked["heads"].values()
    if ends:
        assert server.asked[2]["heads"][header] == value
    assert GAVE not in out["output"] and SECRET not in out["output"]


def test_zabbix_signs_in_at_the_address_its_answers_come_from(gear):
    server = gear("Zabbix server")
    server.says = lambda method, path, body: ({"jsonrpc": "2.0", "result": GAVE if "user.login" in body else [{"hostid": "1"}], "id": 1}, {})
    out = _read(request="POST /zabbix/api_jsonrpc.php", body={"jsonrpc": "2.0", "method": "host.get", "params": {}, "id": 1})
    assert out["exit_code"] == 0, out
    first, second = server.asked
    assert first["line"] == "POST /zabbix/api_jsonrpc.php" and json.loads(first["body"])["params"] == {"username": "ops", "password": SECRET}
    assert "authorization" not in first["heads"] and second["heads"]["authorization"] == f"Bearer {GAVE}"


def test_a_pi_hole_with_no_password_is_asked_without_a_session(gear):
    server = gear("Pi-hole")
    server.says = lambda method, path, body: ({"session": {"valid": True, "sid": None}} if path == "/api/auth" else {"queries": 3}, {})
    out = _read(request="GET /api/stats/summary")
    assert out["exit_code"] == 0 and "3" in out["output"], out
    assert [a["line"] for a in server.asked] == ["POST /api/auth", "GET /api/stats/summary"]
    assert not {"x-ftl-sid", "authorization"} & set(server.asked[1]["heads"])


@pytest.mark.parametrize("notes,refusal", [("Synology NAS", {"success": False, "error": {"code": 400}}), ("Technitium DNS", {"status": "error", "errorMessage": "Invalid"}),
                                           ("Omada controller", {"errorCode": -44106, "msg": "no"})])
def test_a_login_refused_inside_a_200_is_a_refusal(gear, notes, refusal):
    server = gear(notes)
    server.says = lambda *a: (refusal, {})
    out = _read(request=LOOK[notes])
    assert "did not take the login" in out["error"] and len(server.asked) == 1 and SECRET not in out["error"]


def test_one_session_serves_a_whole_plan_and_a_write_carries_its_proof(gear):
    server = gear("Proxmox VE")
    server.says = lambda method, path, body: ({"data": {"ticket": GAVE, "CSRFPreventionToken": "csrf-1"}} if path.endswith("ticket") else {"data": "UPID:a:00:!x"}, {})
    out = _change(steps=[{"on": "Quarry", "request": "POST /api2/json/nodes/a/lxc", "body": {"vmid": 120}, "undo": "DELETE /api2/json/nodes/a/lxc/120", "save": {"job": "data"}},
                         {"on": "Quarry", "request": "PUT /api2/json/nodes/a/lxc/120/config", "body": {"onboot": 1}, "undo": "PUT /api2/json/nodes/a/lxc/120/config"}],
                  check=[{"on": "Quarry", "request": "GET /api2/json/nodes/a/tasks/{job}/status"}])
    assert out["exit_code"] == 0, out
    lines = [a["line"] for a in server.asked]
    assert lines.count("POST /api2/json/access/ticket") == 1 and lines[-1] == "GET /api2/json/nodes/a/tasks/UPID%3Aa%3A00%3A%21x/status"
    assert [a["heads"].get("csrfpreventiontoken") for a in server.asked[1:]] == ["csrf-1", "csrf-1", None]


def test_what_the_model_wrote_itself_is_left_alone(gear):
    server = gear("Portainer", "key")
    out = _read(request="GET /api/x", headers={"Authorization": "Bearer {secret}"})
    assert out["exit_code"] == 0, out
    assert "x-api-key" not in server.asked[0]["heads"]


def test_the_headers_a_maker_wants_on_every_request_are_there(gear):
    server = gear("Cisco Catalyst with IOS XE")
    assert _read(request="GET /restconf/data/x")["exit_code"] == 0
    assert _change(steps=[{"on": "Quarry", "request": "PATCH /restconf/data/x", "body": {"a": 1}, "undo": "DELETE /restconf/data/x"}])["exit_code"] == 0
    assert server.asked[0]["heads"]["accept"] == "application/yang-data+json"
    assert server.asked[1]["heads"]["content-type"] == "application/yang-data+json"


def test_a_step_that_failed_inside_a_200_failed_and_what_came_before_goes_back(gear):
    server = gear("Kea DHCP")
    server.says = lambda method, path, body: ([{"result": 1 if "add" in body else 0, "text": "no such subnet"}], {})
    out = _change(steps=[{"on": "Quarry", "request": "POST /", "body": {"command": "config-reload"}, "undo": {"request": "POST /", "body": {"command": "config-reload"}}},
                         {"on": "Quarry", "request": "POST /", "body": {"command": "reservation-add"}, "undo": {"request": "POST /", "body": {"command": "reservation-del"}}}])
    assert out["exit_code"] == 1 and "it says it failed" in out["output"] and "no such subnet" in out["output"], out


# ── `read` only looks ────────────────────────────────────────────────────────

def _thing(notes):
    return {"name": "Quarry", "notes": notes, "kind": "", "shown_kind": "", "url": "https://192.0.2.1", "seen": None}


CLI = {"jsonrpc": "2.0", "method": "runCmds", "id": 1}


@pytest.mark.parametrize("notes,ask", [
    ("anything", "GET /api/reboot"), ("anything", "GET /cgi-bin/x?action=restart"), ("anything", "GET /api/zones/delete?zone=a"), ("anything", "GET /x/factory-reset"),
    ("anything", "GET /goform/x?cmd=power%20off"), ("anything", "POST /api/list"), ("anything", "PUT /x"), ("anything", "DELETE /x"),
    ("Palo Alto", "GET /api/?type=commit&cmd=%3Ccommit/%3E"), ("Palo Alto", "GET /api/?type=op&cmd=%3Crequest%3E%3Crestart/%3E%3C/request%3E"),
    ("Palo Alto", "GET /api/?type=config&action=delete&xpath=/config"), ("Palo Alto", "GET /api/?type=op&type=commit&cmd=%3Cshow/%3E"),
    ("Palo Alto", "GET /api/?type=keygen&user=a"), ("Palo Alto", {"request": "POST /api/", "form": True, "body": {"type": "config", "action": "set"}}),
    ("Synology NAS", "GET /webapi/entry.cgi?api=SYNO.Core.System&method=reboot"), ("Synology NAS", "GET /webapi/entry.cgi?api=X&method=list&method=delete"),
    ("Synology NAS", "GET /webapi/entry.cgi?api=SYNO.Core.System"),
    ("Technitium DNS", "GET /api/zones/delete?zone=a"), ("Technitium DNS", "GET /api/admin/users/create?user=x"), ("Technitium DNS", "GET /api/cache/flush"),
    ("Juniper Junos", "GET /rpc/request-reboot"), ("Juniper Junos", {"request": "POST /rpc", "body": "<get-x/><request-reboot/>"}),
    ("Juniper Junos", {"request": "POST /rpc", "body": "<get-x><request-reboot/><get-y/></get-x>"}),
    ("Arista EOS", {"request": "POST /command-api", "body": {**CLI, "params": {"cmds": ["enable", "reload now"]}}}),
    ("Arista EOS", {"request": "POST /command-api", "body": {**CLI, "params": {"cmds": ["show version | redirect flash:x"]}}}),
    ("Arista EOS", {"request": "POST /command-api", "body": {**CLI, "params": {"cmds": ["show version\nreload"]}}}),
    ("Arista EOS", {"request": "POST /command-api", "body": {**CLI, "params": {"cmds": [{"cmd": "reload"}]}}}),
    ("Arista EOS", {"request": "POST /command-api", "body": '{"method":"runCmds","params":{"cmds":["reload"]},"params":{"cmds":["show version"]}}'}),
    ("Nexus NX-OS", {"request": "POST /ins", "body": {"ins_api": {"type": "cli_show", "input": "show version ;reload"}}}),
    ("Nexus NX-OS", {"request": "POST /ins", "body": {"ins_api": {"type": "cli_conf", "input": "show version"}}}),
    ("Nexus NX-OS", {"request": "POST /ins", "body": {"ins_api": {"type": "bash", "input": "show version"}}}),
    ("VyOS", {"request": "POST /configure", "body": {"op": "set"}}), ("VyOS", {"request": "POST /reboot", "body": {"op": "show"}}),
    ("MikroTik", {"request": "POST /rest/system/reboot", "body": {}}), ("MikroTik", {"request": "POST /rest/ip/address/print", "body": {"file": "x"}}),
    ("Kea DHCP", {"request": "POST /", "body": {"command": "config-set"}}), ("Kea DHCP", {"request": "POST /", "body": {"command": "lease4-wipe"}}),
    ("Zabbix", {"request": "POST /api_jsonrpc.php", "body": [{"method": "host.get"}, {"method": "host.delete"}]}),
    ("OPNsense", {"request": "POST /api/diagnostics/log/core/firewall/clear", "body": {}}), ("OPNsense", "GET /api/core/system/reboot"),
    ("AdGuard Home", {"request": "POST /control/filtering/set_rules", "body": {}}), ("NetBox", {"request": "POST /api/dcim/devices/", "body": {}}),
    ("Dell iDRAC", {"request": "POST /redfish/v1/Systems/1/Actions/ComputerSystem.Reset", "body": {}}),
])
def test_what_could_change_something_is_not_a_look(notes, ask):
    assert G.only_looks(_thing(notes), R.parse(ask)) is False


@pytest.mark.parametrize("notes,ask", [
    ("anything", "GET /api/updates"), ("anything", "GET /api/v1/rules?start=0&type=A"), ("anything", "GET /metrics"), ("anything", "GET /api/settings"),
    ("anything", "HEAD /"), ("anything", "GET /api/removed-items"), ("OPNsense", {"request": "POST /api/diagnostics/log/core/firewall", "body": {"rowCount": 50}}),
    ("Arista EOS", {"request": "POST /command-api", "body": {**CLI, "params": {"version": 1, "cmds": ["enable", "show vlan"]}}}),
    ("Kea DHCP", {"request": "POST /", "body": {"command": "lease6-get-all"}}), ("Dell iDRAC", "GET /redfish/v1/Chassis/1/Thermal"),
])
def test_what_only_asks_is(notes, ask):
    assert G.only_looks(_thing(notes), R.parse(ask)) is True


def test_a_change_is_refused_by_read_before_anything_is_sent(gear):
    server = gear("Technitium DNS")
    out = _read(request="GET /api/zones/delete?zone=example.com")
    assert "can change something" in out["error"] and not server.asked


def test_a_servers_own_controller_is_only_ever_looked_at(gear):
    server = gear("Dell iDRAC")
    assert _read(request="GET /redfish/v1/Systems")["exit_code"] == 0
    out = _change(steps=[{"on": "Quarry", "request": "POST /redfish/v1/Systems/1/Actions/ComputerSystem.Reset", "body": {"ResetType": "On"}}])
    assert "management controller" in out["error"] and len(server.asked) == 1


def test_a_sheet_somebody_edited_changes_what_is_read_and_never_what_is_allowed(monkeypatch):
    """The gate goes by what ships: a skill of the same name written later, by a
    person or a model, opens nothing."""
    import services.memory.skills as SK
    monkeypatch.setattr(SK.SkillsManager, "index_for", lambda *a, **k: [], raising=False)
    monkeypatch.setattr(SK.SkillsManager, "load", lambda *a, **k: [], raising=False)
    assert G.gear(_thing("Technitium DNS")) == ["technitium-dns"]
    assert not G.only_looks(_thing("Technitium DNS"), R.parse("GET /api/zones/delete"))


# ── what comes back ──────────────────────────────────────────────────────────

def test_a_long_answer_is_cut_to_the_rows_that_were_asked_for(gear):
    server = gear("some appliance")
    server.says = lambda *a: ({"total": 200, "rows": [{"id": n, "name": f"rule {n}", "note": "", "tags": []} for n in range(200)]}, {})
    out = _read(request="GET /api/rules", find="Rule 173")
    assert '"name":"rule 173"' in out["output"] and "rule 17\"" not in out["output"] and '"note"' not in out["output"] and '"total":200' not in out["output"]
    assert "Nothing in the answer holds" in _read(request="GET /api/rules", find="zebra")["output"]


def test_that_there_is_none_is_an_answer():
    assert R.answered('{"rules": [], "next": null}', []) == '{"rules":[],"next":null}'


@pytest.mark.parametrize("held", [
    {"Env": [{"name": "DB_PASSWORD", "value": "hunter2x"}]}, {"Env": ["DB_PASSWORD=hunter2x", "TZ=UTC"]}, {"line": "RESTIC_PASSWORD=hunter2x restic backup"},
    {"settings": [{"key": "smtp_password", "value": "hunter2x"}]},
])
def test_a_password_named_beside_its_value_is_hidden(held):
    said = R.shown(json.dumps(held), [])
    assert "hunter2x" not in said and "••••" in said


@pytest.mark.parametrize("body,failed", [
    ({"success": False, "error": {"code": 105}}, True), ([{"result": 1, "text": "x"}], True), ({"jsonrpc": "2.0", "error": {"code": -32602}, "id": 1}, True),
    ({"errorCode": -1, "msg": "x"}, True), ({"status": "error"}, True), ({"status": "ok"}, False), ({"success": True}, False), ([{"result": 0}], False),
    ({"error": False, "id": 3}, False), ({"error": None}, False), ({"data": None}, False), ({"result": 4}, False), ({"result": "saved"}, False), ({"status": 200}, False),
])
def test_a_failure_said_inside_a_200_is_seen(body, failed):
    assert bool(G.failed_inside(json.dumps(body))) is failed
