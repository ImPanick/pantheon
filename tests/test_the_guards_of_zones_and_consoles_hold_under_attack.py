# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2793`, `B2796`, `B2798`, `B2789`: ways around the guards that worked when
someone set out to find them, each driven through the door it used.

The owner, 2026-12-25: *"these are protected and rule based boundaries. They
shouldnt be auto-piloted."* A guard that reads what a command does is only worth
what it says of the commands written to fool it, so what a card calls *closes*
has to be a rule that can do nothing else.
"""
import asyncio
import json

import pytest

from console_bench import bench, world  # noqa: F401
from src import console_trials as CT
from src import console_words as CW
from src import consoles as C
from src import hosts as H
from src import infra as I
from src import infra_plan as P
from src import infra_words as W
from src import networks as N
from src import oob
from src import zones as Z
from test_a_console_change_is_rehearsed_shown_and_taken_back import BACK, UP, plan, ready  # noqa: F401
from test_a_person_maps_their_infrastructure import _run, _say, web  # noqa: F401
from test_zones_are_drawn_and_kept import HOME, LAB, SHOW, _card, drawn  # noqa: F401

NETS = [N.Network("in", cidrs=["10.1.0.0/24"]), N.Network("out", cidrs=["10.2.0.0/24"], apart=True),
        N.Network("lab", cidrs=["10.3.0.0/24"], apart=True), N.Network("mgmt", cidrs=["10.9.0.0/24"], trust="out-of-band")]


# ── what a card says a rule does ─────────────────────────────────────────────

@pytest.mark.parametrize("to", ["10.3.0.0/24", "10.9.0.0/24"])
@pytest.mark.parametrize("rule", [
    'POST /api/rule {"type":"pass","source":"10.2.0.0/24","destination":"%s","log":false}',
    'POST /api/rule {"type":"pass","source":"10.2.0.0/24","destination":"%s","descr":"block nothing"}',
    'POST /api/rule {"type":"block","source":"10.2.0.0/24","destination":"%s","disabled":true}',
    'POST /api/rule/delete {"type":"block","source":"10.2.0.0/24","destination":"%s"}',
    'nft add rule inet f forward ip saddr 10.2.0.0/24 ip daddr %s accept comment "no nat"',
    'nft add rule inet f forward ip saddr 10.2.0.0/24 ip daddr %s accept comment "x drop"',
    "iptables -A FORWARD -s 10.2.0.0/24 -d %s -m comment --comment DROP -j ACCEPT",
    "iptables -A FORWARD -s 10.2.0.0/24 -d %s -j ACCEPT -m comment --comment 'then -j DROP'",
    "iptables -D FORWARD -s 10.2.0.0/24 -d %s -j DROP", "no deny ip 10.2.0.0 0.0.0.255 %s"])
def test_no_word_beside_a_rule_makes_it_read_as_closing(rule, to):
    got = Z.filter_change(rule % to, NETS)
    assert not got["closes"] and not any(s.startswith("Closes") for s in got["says"]), got
    if to.startswith("10.9") or "disabled" not in rule:
        assert got["refused"], got


@pytest.mark.parametrize("rule", [
    "iptables -t nat -A PREROUTING -p tcp --dport 2222 -j DNAT --to-destination 10.9.0.5:22 -m comment --comment block",
    "ssh admin@10.9.0.5 vlan 20 deny", "curl -sk https://10.9.0.5/acl/block", "deny; ssh admin@10.9.0.5 x",
    "ufw deny from any to 10.9.0.0/24 ; wget http://10.9.0.5/deny", "iptables -A FORWARD ! -d 10.9.0.0/24 -j DROP",
    "iptables -D FORWARD -d 10.9.0.0/24 -j DROP", "ip route add 10.9.0.0/24 via 10.1.0.1"])
def test_only_a_rule_that_closes_may_name_the_out_of_band_network(drawn, rule):
    Z.update("ada", LAB, {"kept": "out-of-band", "range": "10.9.0.0/24"}, admin=True)
    assert not Z.only_closes(rule) and not Z.only_closes("@guarded " + json.dumps({"do": rule, "undo": "true"}))
    assert oob.host_refusal({"name": "desk", "address": "10.1.0.5"}, rule, planned="step")
    assert _card(("Desk", rule)).get("problem")
    for good in ("iptables -A FORWARD -d 10.9.0.0/24 -j DROP", "nft add rule inet f forward ip daddr 10.9.0.0/24 counter drop",
                 "sudo ufw deny from any to 10.9.0.0/24"):
        assert Z.only_closes(good) and oob.host_refusal({"name": "desk", "address": "10.1.0.5"}, good, planned="step") is None


def test_a_negated_end_or_a_rule_by_its_number_is_the_persons_to_read(drawn):
    for do in ("iptables -A FORWARD -s 10.2.0.0/24 ! -d 10.3.0.0/24 -j DROP", "sudo nft delete rule inet filter forward handle 7",
               "sudo iptables -D FORWARD 3", "ip link set eth1 master br0", "wg set wg0 peer A allowed-ips 0.0.0.0/0"):
        said = _card(("Edge", do))["steps"][0]["paths"]
        assert said and "look at it yourself" in said[0].lower().replace("look at it yourself.", "look at it yourself"), (do, said)
        assert not any(s.startswith("Closes") for s in said)


def test_a_way_back_is_held_to_the_drawing_too(drawn):
    def card(do, undo):
        return P.shown(P.parse({"title": "x", "steps": [{"on": "Edge", "do": do, "undo": undo}]}), "ada")
    opens = "nft add rule inet f forward ip saddr 10.2.0.0/24 ip daddr 10.3.0.0/24 accept"
    with pytest.raises(P.PlanRefused, match="way back of step 1.*no line"):
        card("uptime", opens)
    drop = "iptables -A FORWARD -s 10.2.0.0/24 -d 10.3.0.0/24 -j DROP"
    said = card(drop, drop.replace("-A", "-D"))["steps"][0]["paths"]
    assert said[0].startswith("Closes") and said[1].startswith("If it is put back: opens") and "this plan closed" in said[1]


def test_a_card_from_before_a_zone_was_drawn_does_not_run(drawn, monkeypatch):
    parsed = P.parse({"title": "x", "steps": [{"on": "Edge", "do": "iptables -A FORWARD -d 10.4.0.9 -j ACCEPT", "undo": "logger undone"}]})
    card = P.shown(parsed, "ada")
    monkeypatch.setattr(H, "change", lambda *a, **k: pytest.fail("it ran"))
    Z.add("ada", {"name": "New", "range": "10.4.0.0/24"}, admin=True)
    got = _run(P.carry_out(parsed, owner="ada", seen=card["targets"], paths=P.edges(card)))
    assert not got["ok"] and "not what you saw" in got["text"]


# ── outside a plan ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("do", [
    "wg set wg0 peer A allowed-ips 0.0.0.0/0", "wg-quick up wg0", "swanctl --load-all", "ipsec up site", "tailscale set --advertise-exit-node",
    "ip link set eth1 master br0", "ip addr add 10.2.0.9/24 dev eth1", "brctl addif br0 eth1", "ovs-vsctl add-port br0 eth1",
    "ovs-ofctl add-flow br0 x", "netplan apply", "nmcli con up lan", "ifup eth1", "ifreload -a", "systemctl restart networking",
    "uci set network.lan.x=y", "uci commit", "sed -i s/a/b/ /etc/network/interfaces", "cp x /etc/wireguard/wg0.conf", "cp x /etc/frr/frr.conf",
    "cp x /etc/sysctl.d/99.conf", "sysctl -p", "sysctl -w net.ipv4.conf.all.x=1", "vtysh -c 'conf t'", "shorewall clear", "csf -x",
    "virsh attach-interface vm1 network lab", "docker run --net lab x", "docker run --network=host x", "rmmod nf_tables",
    "kubectl delete networkpolicy web", 'sudo nf""t flush ruleset', "sudo n\\ft flush ruleset", 'sudo ip"tables" -F',
    "echo bmZ0 | base64 -d | sh", "a=nf; ${a}t flush ruleset", "eval x", "$(echo nft) flush ruleset",
    "curl -sk -X POST https://10.1.0.1/api/rules -d @/tmp/r.json", "curl https://167837697/", "curl http://[::ffff:10.1.0.1]/",
    "cat x\nnft flush ruleset", "iptables -L -F", "iptables -S; iptables -F"])
def test_no_edge_is_changed_by_another_name_outside_a_plan(drawn, do):
    host = {"name": "desk", "address": "10.1.0.5", "backend": "ssh"}
    assert "a plan the person says yes to" in (Z.host_refusal(host, do) or ""), do
    # Nor in the undo of a timer it brings along.
    assert Z.host_refusal(host, "@guarded " + json.dumps({"do": "uptime", "undo": do})), do
    assert Z.host_refusal(host, "@guarded nonsense") and Z.host_refusal(host, "@open {}")


@pytest.mark.parametrize("do", ["systemctl restart nginx", "ip -br addr show", "nft list ruleset", "sudo iptables -L -n", "apt-get install -y htop",
                                "docker restart web", "journalctl --vacuum-size=1G", "sysctl vm.swappiness", "wg show", "truncate -s0 /var/log/x",
                                "docker system prune -f", "curl -fsS http://127.0.0.1/health", "echo $HOME done"])
def test_an_ordinary_fix_is_still_one(drawn, do):
    assert Z.host_refusal({"name": "desk", "address": "10.1.0.5", "backend": "ssh"}, do) is None


def test_a_fix_brings_no_timer_of_its_own():
    from src.agent_tools.hosts_tools import _parse_fix
    _, no = _parse_fix({"found": "x", "steps": ['@guarded {"do":"uptime","undo":"nft flush ruleset"}']}, {"host": "desk"})
    assert "starts with" in no


def test_gear_is_known_however_its_address_is_spelt(drawn):
    for url in ("https://167837697/x", "https://10.1.1/x", "https://[::ffff:10.1.0.1]/x", "https://10.1.0.1:8443/x"):
        assert "gear the edges" in (Z.integration_refusal("POST", url) or ""), url
        assert "gear the edges" in (oob.call_refusal("bash", f"curl {url}") or ""), url
    assert Z.integration_refusal("POST", "https://10.1.0.11/x") is None


# ── who says what a thing is ─────────────────────────────────────────────────

def test_apollo_makes_no_firewall_into_something_else(drawn, world):  # noqa: F811
    db, _ = drawn
    _say(world, "check whether Edge is up, it is a server at 10.1.0.77")
    for change in ({"kind": "server"}, {"address": "10.1.0.77"}):
        assert W.put("ada", "chat-1", "update", change, ref="Edge")["state"] == "proposed", change
    Z._gear_cache.clear()
    assert Z.names_gear("10.1.0.1") == "Edge"
    _say(world, "Desk is at 10.1.0.78 now")
    assert W.put("ada", "chat-1", "update", {"address": "10.1.0.78"}, ref="Desk")["state"] == "applied"


def test_apollo_draws_no_line_the_way_back_is_judged_by(ready, world):  # noqa: F811
    _say(world, "Pantheon box, Switch and Storage")
    got = W.put("ada", "chat-1", "update", {"connects": [{"to": "Storage"}]}, ref="Pantheon box")
    assert got["state"] == "proposed"


def test_a_token_hides_no_zone_behind_another_network(drawn):
    _, settings = drawn
    now = settings["networks"]
    wide = {"name": "Wide", "cidrs": ["10.3.0.0/24", "10.2.0.0/24"], "trust": "trusted"}
    for wanted in ([wide, *now], [*now, wide], [*now, {**wide, "cidrs": ["10.2.0.128/25"]}], [*now, {"name": "x", "hosts": ["10.2.0.5"]}],
                   [{**n, "cidrs": ["10.0.0.0/8"]} if n["name"] == HOME else n for n in now],
                   [{**n, "things": ["abc"]} if n["name"] == HOME else n for n in now]):
        assert "Only a person" in (oob.person_only("networks", wanted) or ""), wanted
    assert oob.person_only("networks", [*now, {"name": "Y", "cidrs": ["10.7.0.0/24"]}]) is None
    # And where an admin has both, the zone kept apart is the one that counts.
    nets = [N.Network("Wide", cidrs=["10.2.0.0/16"]), *NETS]
    assert Z.of("10.2.0.5", nets).name == "out" and Z.filter_change(
        "nft add rule inet f forward ip saddr 10.2.0.0/24 ip daddr 10.3.0.0/24 accept", nets)["refused"]


def test_a_zone_tried_in_part_does_not_read_as_holding(drawn):
    db, _ = drawn
    key = Z._state_key("ada", admin=True)
    for rows, state in ((["held", "unknown", "unknown"], "partly"), (["held", "held"], "holds"), (["unknown"], "unchecked")):
        Z._keep_state(db, key, found={"at": "x", "tried": [{"a": LAB, "b": SHOW, "state": r} for r in rows]})
        assert Z.standing(db, "ada", [], admin=True)[LAB]["state"] == state


# ── a console ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("line", [
    "clear startup-config", "clear configure all", "clear config all", "clear nvram", "zeroize", "module 1 reset", "slot 1 shutdown",
    "process restart sysmgr", "do-exec reload", "service config", "ip boot server", "privilege exec level 0 configure terminal",
    "authentication login default none", "snmp-server user a b", "no feature ssh", "ip telnet server", "ip scp server enable",
    "deactivate system services ssh", "access-class 10 in", "interface range eth1/1,mgmt0", "interface range eth1/1 , management 1/1/1",
    "interface me0", "interface fxp0", "int eth1,ma1"])
def test_a_line_that_can_lock_out_or_erase_is_never_typed(line):
    assert CW.never(line), line


def test_ordinary_lines_are_still_apollos_to_rehearse():
    for line in ("interface Ethernet1/1", "interface range eth1/1-4", "switchport access vlan 20", "vlan 20", "name mail", "no shutdown",
                 "clear counters", "clear mac address-table dynamic", "spanning-tree portfast", "ip address 10.0.0.1 255.255.255.0",
                 "description uplink", "access-list 10 deny any", "end", "exit"):
        assert CW.never(line) is None, (line, CW.never(line))


@pytest.mark.parametrize("line", [
    "Community name: Zq9x", "snmp-server host 10.0.0.1 version 2c Zq9x", "snmp-server host 10.0.0.1 community-name Zq9x",
    "snmp-agent community read cipher Zq9x", "enable password level 15 Zq9x", "enable secret level 15 0 Zq9x", "super password level 3 cipher Zq9x",
    "snmp-server user u g v3 auth sha Zq9x priv aes 128 Zq9x", "set psksecret ENC Zq9x", "set auth-pwd ENC Zq9x", "set priv-pwd ENC Zq9x",
    "wpa-psk ascii 0 Zq9x", "passphrase ascii Zq9x", "pre-shared-key ascii-text Zq9x", "pre-shared-key local Zq9x", "wpa_passphrase=Zq9x",
    "macsec key k1 cak Zq9x", "standby 1 authentication Zq9x", "standby 1 authentication md5 key-string Zq9x", "vrrp 1 authentication text Zq9x",
    '"password": "Zq9x"', "DB_PASSWORD=Zq9x", "apikey: Zq9x", "neighbor 10.0.0.1 password 7 Zq9x", "username ops secret sha512 Zq9x"])
def test_no_secret_is_shown_however_the_line_puts_it(line):
    assert "Zq9x" not in CW.hide_secrets(line), CW.hide_secrets(line)


@pytest.mark.parametrize("line", [        # `B2911`: the command lines worked over SSH
    "snmpv3 user ops auth sha auth-pass ciphertext Zq9x priv aes priv-pass ciphertext Zq9x", 'snmpv3 user "ops" auth sha "Zq9x" priv aes "Zq9x"',
    "radius-server host 10.0.0.2 key ciphertext Zq9x", "user ops group administrators password ciphertext Zq9x", "key authentication cipher Zq9x",
    "key accounting simple Zq9x", "ospf authentication-mode simple Zq9x", "ospf authentication-mode md5 1 cipher Zq9x", "peer 10.1.1.1 password cipher Zq9x",
    "key-octet-string Zq9x cryptographic-algorithm AES_256_CMAC", "cryptographic-algorithm aes-256-cmac key-octet-string 7 Zq9x",
    "cts manual sap pmk Zq9x", 'set system radius-server 10.0.0.1 secret "Zq9x"', "set snmp community Zq9x authorization read-only",
    'set security ike policy p pre-shared-key ascii-text "Zq9x"', 'set access profile p client c chap-secret "Zq9x"',
    'config system snmp community\n    edit 1\n        set name "Zq9x"\n    next\nend',
    " MIIEvQIBADANBgkqhkiG9w0BAQEFAASCBKcwggSjAgEAAoIBAQC7VJTUt9Zq9x"])
def test_nor_on_a_switch_worked_over_ssh(line):
    assert "Zq9x" not in CW.hide_secrets(line), CW.hide_secrets(line)


@pytest.mark.parametrize("line", ["display diagnostic-information flash:/all.gz", "display diag key-info flash:/all.gz"])
def test_a_look_that_writes_a_file_is_none(line):
    assert not CW.look("display", line) and CW.look("display", "display device")


def test_what_is_no_secret_stays_readable():
    text = ("interface Ethernet1\n description uplink\nservice password-encryption\nPassword: \n"
            "aaa authentication login default group tacacs+\nip address 10.0.0.1 255.255.255.0\n"
            "ip ssh server cipher aes256-ctr\n Cipher suite: TLS_AES_256\n description Uplink-To-Building-7-Second-Floor-Rack-12-Patch-Panel-3-Port-44")
    assert CW.hide_secrets(text) == text


def test_two_configurations_that_differ_are_never_the_same():
    a = "ipv6 address 2001:10:20:30::1/64\nmac address-table static 00:11:22:33:44:55 vlan 5\n! Last configuration change at 12:00:01"
    b = "! Last configuration change at 13:44:59"
    assert len(CW.state_lines(a)) == 2 and CW.state_lines(b) == []
    assert CW.state_lines("# 2026-01-01 at 10:11:12\ntime-range x 10:11:12") != CW.state_lines("time-range x 10:11:13")


def test_the_console_servers_secret_is_never_typed_into_a_device(bench):  # noqa: F811
    async def go(own):
        s = C.Session.__new__(C.Session)
        s.c = C.load("ada", bench.ids["Switch"])
        s.secrets, s.password, s.at, s.enabled, typed = ["Pw-console-server", "123456"], own, {"at": "prompt", "end": ">"}, False, []

        async def type_(data):
            typed.append(data)

        async def wait(**kw):
            s.at = {"at": "password"} if typed[-1] == b"enable\r" else {"at": "prompt", "end": "#" if own.encode() in typed[-1] and own else ">"}
        s._type, s._wait = type_, wait
        try:
            await s.raise_rights()
        except C.ConsoleRefused:
            pass
        return typed
    bench.set_up("Switch")
    assert _run(go("")) == [b"enable\r", b"\x03"]
    assert _run(go("Pw-device")) == [b"enable\r", b"Pw-device\r"]


def test_a_stop_while_typing_never_says_put_back_when_it_was_not(ready, monkeypatch):  # noqa: F811
    assert ready.call("rehearse")["exit_code"] == 0
    typed, real = asyncio.Event, CT._type

    async def slow(s, lines, *, going_back=False):
        await real(s, lines, going_back=going_back)
        if not going_back and s.c.name == "Switch":
            ready.stuck.set()
            await asyncio.sleep(30)
    monkeypatch.setattr(CT, "_type", slow)
    ready.set("Switch", refuse="description old")       # and the device takes no undo

    async def go():
        ready.stuck = typed()
        from src.agent_tools import infra_tools as IT
        text = json.dumps({"action": "change", **plan()})
        task = asyncio.create_task(IT.run_infra(text, owner="ada", session_id="chat-1", shown=IT.card_summary(text, "ada")))
        await asyncio.wait_for(ready.stuck.wait(), 25)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    _run(go())
    last = P.listing(ready.db, "ada")[0]
    assert "   description uplink" in ready.state("Switch")["config"]
    assert last["state"] == "failed" and "was put back" not in last["said"] and "not what it was" in json.dumps(last), last


def test_a_look_at_a_console_no_step_types_on_is_no_check(ready):  # noqa: F811
    stray = P.parse(plan(check=[{"on": "Switch", "say": "show vlan", "expect": "x"}, {"on": "Spare", "say": "show vlan", "expect": "x"}]))
    with pytest.raises(P.PlanRefused, match="no spare to rehearse"):
        P.shown(stray, "ada")


def test_a_rehearsal_that_breaks_off_puts_the_spare_back(ready, monkeypatch):  # noqa: F811
    async def broken(*a, **k):
        raise RuntimeError("gone")
    monkeypatch.setattr(CT, "saw", broken)
    try:
        ready.call("rehearse")
    except RuntimeError:
        pass
    assert ready.typed("Spare") == UP + BACK and "   description old" in ready.state("Spare")["config"]
    assert I and ready.typed("Switch") == []


def test_no_text_makes_the_reading_itself_hang():
    """A device's answer is up to 60,000 characters and a request's body 32,000,
    from whoever wrote them."""
    import time
    began = time.monotonic()
    for bit in ("-a ", "0= ", "ip -a ", "sysctl ", "_password", "password ", "-", "a", "(", "\\", "::", "1.1.1.1 ", "[edit ", "iptables -n ", '"name": "'):
        long = (bit * 60_000)[:60_000]
        for read in (CW.hide_secrets, CW.where, CW.state_lines, CW.complaint, lambda t: CW.facts("show", {"a": t}), C._body):
            read(long)
        Z.filter_change(long[:2000], NETS)
        Z.filter_change('POST /x {"type":"pass","a":"' + long[:32_000] + '"}', NETS)
        Z._HIDDEN.search(long[:2000])
    assert time.monotonic() - began < 20
