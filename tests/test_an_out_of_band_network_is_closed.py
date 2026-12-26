# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2790`–`B2792`. A network an admin marks out-of-band is reached by nothing
but a console: the kernel refuses it to every command in a workstation, no
command runs on Pantheon's own machine meanwhile, and a call or a change that
names an address there is refused, however it spells it.

Each test is an attempt to get there another way. The addresses are the
documentation ranges (RFC 5737, RFC 3849).
"""
import asyncio
import json
import shutil
import subprocess
import sys
import textwrap
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from netagent import guard
from src import command_place, networks as N, oob
from src.workstation_client import WorkstationError
from workstation import gate as G, netrules as R
from workstation.agentd import WorkstationError as DaemonError

ROOT = Path(__file__).resolve().parents[1]
OOB = {"name": "consoles", "cidrs": ["198.51.100.0/24", "2001:db8:5::/64"], "hosts": ["bmc-one.lan"],
       "trust": "out-of-band"}
LAN = {"name": "lan", "cidrs": ["203.0.113.0/24"], "trust": "trusted"}


@pytest.fixture
def settings(monkeypatch):
    kept = {"networks": [OOB, LAN]}
    real = __import__("src.settings", fromlist=["get_setting"]).get_setting
    monkeypatch.setattr("src.settings.get_setting", lambda k, d=None: kept[k] if k in kept else real(k, d))
    return kept


# ── the mark ─────────────────────────────────────────────────────────────────

def test_an_out_of_band_network_needs_a_range_the_kernel_can_hold():
    assert N.validate_networks([OOB]) == []
    assert "address range" in N.validate_networks([{**OOB, "cidrs": []}])[0]
    for wide in ("0.0.0.0/0", "127.0.0.0/8", "10.0.0.0/7", "::/0"):
        assert "too wide" in N.validate_networks([{**OOB, "cidrs": [wide]}])[0], wide


def test_a_persons_own_network_cannot_be_out_of_band():
    from src.person_networks import validate
    assert any("out-of-band" in p for p in validate(MagicMock(), "ada", [{**OOB, "hosts": []}]))


def test_nothing_ordinary_connects_there(settings):
    assert "highest privilege" in N.untrusted_refusal("198.51.100.9")
    assert "out-of-band" in N.untrusted_refusal("innocent.example", "198.51.100.9")
    assert {"name": "consoles", "cidrs": OOB["cidrs"]} in N.untrusted_ranges()
    from src.url_safety import check_outbound_url
    ok, why = check_outbound_url("http://innocent.example/", resolver=lambda h: ["198.51.100.9"])
    assert not ok and "out-of-band" in why


def test_a_broader_network_listed_first_does_not_open_it(settings):
    settings["networks"] = [{"name": "all", "cidrs": ["198.51.0.0/16"], "trust": "trusted"}, OOB]
    assert N.network_for("198.51.100.9") == "all"
    assert "out-of-band" in N.untrusted_refusal("198.51.100.9")


# ── by name ──────────────────────────────────────────────────────────────────

SPELLINGS = [
    "ssh admin@198.51.100.7", "curl http://198.51.100.7/", "nmap 198.51.100.0/24", "nmap 198.51.0.0/16",
    "curl http://3325256711/", "curl http://0xc6336407/", "curl http://0306.063.0144.07/",
    "curl http://198.51.25607/", "ping 0xc6.0x33.0x64.0x7", "ssh bmc-one.lan", "ssh BMC-ONE.LAN",
    "curl http://[::ffff:198.51.100.7]/", "ping6 2001:db8:5::12", "ssh user@2001:DB8:5:0:0:0:0:12",
    "for i in 1 2 3; do nc -z 198.51.100.7 22; done", "x=198.51.100.7:22",
]


@pytest.mark.parametrize("command", SPELLINGS)
def test_a_command_naming_an_address_there_is_refused(settings, command):
    assert "consoles" in (oob.call_refusal("bash", command) or "")
    assert oob.call_refusal("mcp__anything__run", {"x": command})
    assert oob.host_refusal({"name": "web", "address": "203.0.113.5"}, command)


@pytest.mark.parametrize("command", [
    "ls -la", "pip install foo==3.14", "curl http://203.0.113.9/", "ip route add 10.0.0.0/8 via 203.0.113.1",
    "echo 1735000000", "ssh notbmc-one.lan", "ssh bmc-one.lan.example", "date +%s", "echo 12:34:56",
    "sleep 100", "git log 198.51", "echo '{\"build\": 20261225}'"])
def test_an_ordinary_command_is_not(settings, command):
    assert oob.call_refusal("bash", command) is None
    assert oob.host_refusal({"name": "web", "address": "203.0.113.5"}, command) is None


def test_json_escapes_do_not_hide_an_address(settings):
    hidden = '{"url": "http:\\/\\/\\u0031\\u0039\\u0038.51.100.7/"}'
    assert "198.51.100.7" not in hidden
    assert oob.call_refusal("web_fetch", hidden)


def test_a_tool_that_cannot_connect_may_say_the_address(settings):
    assert oob.call_refusal("manage_memory", "the console server is 198.51.100.7") is None


def test_with_nothing_marked_nothing_is_refused(settings):
    settings["networks"] = [LAN, {**OOB, "trust": "trusted"}]
    assert oob.call_refusal("bash", "ssh 198.51.100.7") is None
    assert not command_place.refused_here("bash", False)


async def _call(tool, content, **kw):
    from src.agent_tools import ToolBlock
    from src.tool_execution import NO_TOOL_SECURITY_CONTEXT, execute_tool_block
    return (await execute_tool_block(ToolBlock(tool, content), session_id="s", owner="ada",
                                     security_context=NO_TOOL_SECURITY_CONTEXT, **kw))[1]


def test_the_refusal_is_at_the_door_every_tool_goes_through(settings):
    out = asyncio.run(_call("bash", "ssh 198.51.100.7"))
    assert out["policy"] == "out_of_band" and out["blocked"]


# ── commands on Pantheon's own machine ───────────────────────────────────────

def test_commands_run_in_a_workstation_or_not_at_all_while_one_is_marked(settings):
    for tool in ("bash", "python", "git", "shell_with_login"):
        assert command_place.refused_here(tool, False), tool
        assert not command_place.refused_here(tool, True), tool
    said = command_place.refusal("bash")[1]
    assert said["policy"] == "out_of_band" and "consoles" in said["error"]


# ── the hosts Pantheon signs in to ───────────────────────────────────────────

def test_every_change_on_a_host_goes_through_the_refusal(settings, monkeypatch):
    from src import host_ssh, hosts

    async def ran(*a, **k):
        raise AssertionError("it ran")
    monkeypatch.setattr(host_ssh, "run", ran)
    there = {"id": "1", "name": "bmc", "backend": "ssh", "address": "198.51.100.7"}
    lan = {"id": "2", "name": "web", "backend": "ssh", "address": "203.0.113.5"}
    monkeypatch.setattr(hosts, "backend_refusal", lambda *a, **k: None)
    for host, command in ((there, "systemctl restart x"), (lan, "ssh 198.51.100.7 reload")):
        for root in (False, True):
            out = asyncio.run(hosts.change(host, command, root=root))
            assert out["refused"] and "out-of-band" in out["error"]


@pytest.mark.parametrize("command,ok", [
    ("ipmitool lan print 1", True), ("ipmitool sensor", True), ("ipmitool chassis power status", True),
    ("racadm getsysinfo", True), ("racadm get iDRAC.NIC", True), ("idracadm7 lclog view", True),
    ("ipmitool lan set 1 ipaddr 203.0.113.9", False), ("ipmitool -I open chassis power cycle", False),
    ("ipmitool user set password 2 x", False), ("ipmitool raw 0x06 0x02", False), ("ipmitool mc reset cold", False),
    ("racadm racreset", False), ("racadm set iDRAC.NIC.DHCPEnable 1", False), ("racadm systemerase bios", False),
    ("racadm fwupdate -g -u -a 203.0.113.9", False), ("racadm serveraction hardreset", False)])
def test_a_root_shell_on_a_server_cannot_write_its_own_controller(command, ok):
    assert guard.check(command).allowed is ok


# ── the kernel ───────────────────────────────────────────────────────────────

_NETNS = textwrap.dedent(r"""
    import errno, fcntl, json, os, socket, struct, subprocess, sys
    sys.path.insert(0, sys.argv[1])
    from workstation import netrules as R
    mode, uids = sys.argv[2], ((20000, 59999) if sys.argv[3] == "accounts" else None)
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True)
    for a in ("198.51.100.7/32", "203.0.113.5/32"):
        subprocess.run(["ip", "addr", "add", a, "dev", "lo"], check=True)
    subprocess.run("ip link add d0 type veth peer name d1 && ip addr add 192.88.99.5/24 dev d0 && "
                   "ip link set d1 up && ip link set d0 up && ip route add default via 192.88.99.1", shell=True, check=True)
    ls = {}
    for a in ("198.51.100.7", "203.0.113.5"):
        ls[a] = socket.socket(); ls[a].bind((a, 0)); ls[a].listen(8)
    closed = R.clean_closed(["198.51.100.0/24", "2001:db8:5::/64"])
    R.apply(R.closed_ruleset(closed, uids=uids))
    R.apply(R.ruleset(mode))                     # the mode is written after, and says accept
    def attempt(a, uid):
        pid = os.fork()
        if pid == 0:
            if uid: os.setgid(uid); os.setuid(uid)
            c = socket.socket(); c.settimeout(2)
            os._exit(c.connect_ex((a, ls[a].getsockname()[1])) or 0)
        return errno.errorcode.get(os.waitpid(pid, 0)[1] >> 8, "OK")
    out = {who + ":" + a: attempt(a, uid) for a in ls for who, uid in (("root", 0), ("account", 20001))}
    out["held"] = R.closed_in_force(closed)
    out["other"] = R.closed_in_force(["198.51.0.0/16"])
    out["self_test"] = R.self_test() if uids is None else None
    # A connection opened from there is still answered.
    c = socket.socket(); c.bind(("198.51.100.7", 0)); c.settimeout(2)
    out["answered"] = errno.errorcode.get(c.connect_ex(("203.0.113.5", ls["203.0.113.5"].getsockname()[1])), "OK")
    R.apply(R.closed_ruleset([])); out["lifted"] = R.closed_in_force([])
    print(json.dumps(out))
""")


@pytest.mark.parametrize("mode,scope", [("full", "gate"), ("internet", "gate"), ("full", "accounts")])
def test_the_kernel_refuses_it_whatever_the_mode_lets_through(mode, scope):
    if not (shutil.which("unshare") and shutil.which("nft") and shutil.which("ip")) or \
            subprocess.run(["unshare", "-n", "nft", "list", "ruleset"], capture_output=True).returncode:
        pytest.skip("needs root, unshare, ip and nft")
    done = subprocess.run(["unshare", "-n", sys.executable, "-c", _NETNS, str(ROOT), mode, scope],
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    out = json.loads(done.stdout)
    assert out["account:198.51.100.7"] == "EHOSTUNREACH"
    assert out["root:198.51.100.7"] == ("EHOSTUNREACH" if scope == "gate" else "OK")
    assert out["root:203.0.113.5"] == out["account:203.0.113.5"] == "OK"
    assert out["held"] and not out["other"] and out["self_test"] == ("refused" if scope == "gate" else None)
    assert out["answered"] == "OK" and out["lifted"]


def test_the_gate_closes_it_before_the_mode_opens_anything(tmp_path):
    from tests.test_the_workstation_network_is_the_one_chosen import FakeNft
    order = []

    class Nft(FakeNft):
        def __call__(self, argv, stdin=None):
            if stdin:
                order.append("closed" if R.CLOSED_TABLE in stdin else "mode")
            return super().__call__(argv, stdin)

    def gate(nft):
        return G.Gate(tmp_path, run=nft, nft="nft", self_test=lambda: "refused", resolvers=lambda: [])
    first = gate(Nft())
    assert first.set_closed(["198.51.100.0/24"])["closed"] == ["198.51.100.0/24"]
    order.clear()
    nft = Nft()
    again = gate(nft)
    assert again.start()["closed"] == ["198.51.100.0/24"] and order == ["closed", "mode"]
    nft.closed = None       # taken off behind its back
    assert again.health()["closed"] is None
    nft.refuse = True
    with pytest.raises(DaemonError):
        again.set_closed(["198.51.100.0/24"])
    for bad in ("198.51.100.0/24", ["nonsense"], [None], ["1.2.3.4"] * 300):
        with pytest.raises(DaemonError):
            again.set_closed(bad)


def test_a_machine_the_vm_host_starts_cannot_lift_the_rules(monkeypatch):
    from workstation import vm
    show = [sys.executable, "-c", "print(open('/proc/self/status').read())"]
    monkeypatch.delenv(vm.OWN_NAMESPACE_ENV, raising=False)
    assert vm.confined(show) == show
    monkeypatch.setenv(vm.OWN_NAMESPACE_ENV, "1")
    if vm.confined(show) == show:
        pytest.skip("needs setpriv, and root with NET_ADMIN")
    said = dict(ln.split(":\t") for ln in subprocess.run(vm.confined(show), capture_output=True, text=True,
                                                        check=True).stdout.splitlines() if ln.startswith("Cap"))
    assert not any(int(v, 16) >> R.CAP_NET_ADMIN & 1 for v in said.values())


def test_the_vm_host_says_only_what_the_kernel_took(tmp_path, monkeypatch):
    from workstation import vm
    fleet = vm.Fleet.__new__(vm.Fleet)
    fleet.state = tmp_path
    done = []
    monkeypatch.setattr(R, "apply", lambda text, **k: done.append(text))
    monkeypatch.setattr(R, "capability", lambda *a, **k: True)
    monkeypatch.setattr(R, "self_test", lambda: "refused")
    monkeypatch.setattr(R, "closed_in_force", lambda closed, **k: True)
    monkeypatch.delenv(vm.OWN_NAMESPACE_ENV, raising=False)
    fleet.set_closed(["198.51.100.0/24"])           # shares its network with something else: it writes nothing
    assert fleet.closed_report() == {"closed": None, "closed_by": "none"} and not done
    monkeypatch.setenv(vm.OWN_NAMESPACE_ENV, "1")
    fleet._close_again()                            # and what it was told is kept for the next start
    assert fleet.closed_report() == {"closed": ["198.51.100.0/24"], "closed_by": "host"} and len(done) == 1
    monkeypatch.setattr(R, "closed_in_force", lambda closed, **k: False)
    fleet.set_closed(["198.51.100.0/24"])
    assert fleet.closed_report()["closed_by"] == "none"


# ── a workstation that can't hold it runs nothing ────────────────────────────

class Station:
    def __init__(self, **says):
        self.says, self.told = {"sudo": True, **says}, []

    async def config(self, **s):
        self.told.append(s)
        if self.says.get("closed_by", "none") != "none":
            self.says["closed"] = s["closed"]
        return dict(self.says)


class Gate:
    def __init__(self, takes=True):
        self.takes, self.told = takes, []

    async def set_closed(self, closed):
        self.told.append(closed)
        return {"closed": closed if self.takes else None}


def _sync(station, gate=None, held=None):
    from src.workstation_access import _sync_closed
    daemon = dict(station.says)
    if gate is not None:
        daemon["network_gate"] = held if held is not None else {"closed": []}
    asyncio.run(_sync_closed(station, gate, daemon))
    return daemon


def test_the_ranges_reach_whoever_stands_in_front(settings):
    want = N.closed_ranges()
    assert want == ["198.51.100.0/24", "2001:db8:5::/64"]
    gate = Gate()
    assert _sync(Station(closed=None, closed_by="none"), gate)["closed_held_by"] == "host" and gate.told == [want]
    vm = Station(closed=[], closed_by="host")
    assert _sync(vm)["closed_held_by"] == "host" and vm.told == [{"closed": want}]
    assert _sync(Station(closed=want, closed_by="accounts", sudo=False))["closed_held_by"] == "accounts"


@pytest.mark.parametrize("station,gate,held", [
    (Station(), None, None),                                                # from before this existed
    (Station(closed=None, closed_by="none"), None, None),                   # can't write rules
    (Station(closed=[], closed_by="accounts", sudo=True), None, None),      # root there could lift it
    (Station(), Gate(), {"mode": "full"}),                                  # an old gate
    (Station(), Gate(takes=False), None)])
def test_a_workstation_that_cannot_hold_it_runs_nothing(settings, station, gate, held):
    with pytest.raises(WorkstationError) as e:
        _sync(station, gate, held)
    assert "out-of-band" in str(e.value)


def test_with_nothing_marked_an_old_workstation_is_asked_nothing(settings):
    settings["networks"] = [LAN]
    station = Station()
    assert _sync(station)["closed_held_by"] is None and station.told == []


# ── the switches and the mark are a person's ─────────────────────────────────

def test_only_a_person_opens_it_and_anyone_may_close_it(settings):
    assert oob.person_only("consoles_stopped", True) is None
    assert oob.person_only("consoles_enabled", False) is None
    assert oob.person_only("consoles_enabled", True) and oob.person_only("consoles_stopped", False) is None
    settings.update(consoles_enabled=True, consoles_stopped=True)
    assert oob.person_only("consoles_enabled", True) is None, "what is so already opens nothing: a backup restores"
    assert oob.person_only("consoles_stopped", False)
    settings.update(consoles_enabled=False, consoles_stopped=False)
    assert oob.person_only("networks", [OOB, LAN, {**LAN, "name": "new"}]) is None
    for moved in ([LAN], [], [{**OOB, "trust": "trusted"}], [{**OOB, "enabled": False}],
                  [{**OOB, "cidrs": ["198.51.100.0/25"]}], "[]", "nonsense", None):
        assert oob.person_only("networks", moved), moved


def test_the_agent_may_not_touch_either_switch():
    from src.agent_tools.admin_tools import do_manage_settings
    for key in ("consoles_enabled", "consoles_stopped"):
        said = asyncio.run(do_manage_settings(json.dumps({"action": "set", "key": key, "value": "true"}), owner="ada"))
        assert "can't change it" in said["response"]


def test_consoles_are_off_until_turned_on_and_unreadable_settings_stop_them(settings, monkeypatch):
    assert oob.refusal() == oob.OFF
    settings["consoles_enabled"] = True
    assert oob.refusal() is None
    settings["consoles_stopped"] = True
    assert oob.refusal() == oob.STOPPED

    def broken(*a, **k):
        raise OSError("gone")
    monkeypatch.setattr("src.settings.get_setting", broken)
    assert oob.stopped()
