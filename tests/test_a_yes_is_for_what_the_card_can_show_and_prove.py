# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a plan's card shows is what runs, on the machine it showed, and its way back and
its checks are ones: an undo that changes nothing puts nothing back, and a check that
always passes proves nothing. Both are said to the model before a person is asked.

Driven: the real parser, card, tool and change gate (`host_standin.py`).
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from host_standin import AT, yard  # noqa: F401  (fixture)
from src import hosts as H
from src import infra_plan as P
from src import infra_request as R
from test_a_person_maps_their_infrastructure import world  # noqa: F401  (fixture)


def _key():
    from cryptography.hazmat.primitives import serialization as ser
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    return Ed25519PrivateKey.generate().public_key().public_bytes(ser.Encoding.OpenSSH, ser.PublicFormat.OpenSSH).decode()


@pytest.mark.parametrize("then", ["its key", "its port", "another by that name"])
def test_another_way_in_than_the_card_was_for_runs_nothing(yard, then):  # noqa: F811
    f = yard.rack.dir / "a"
    plan = {"title": "x", "steps": [{"on": "Rack", "do": f"touch {f}", "undo": f"rm {f}"}]}
    card, was = yard.card(plan), H.load_by_name("rack-box")
    if then == "another by that name":
        H.delete_host(was["id"])
        H.save_host({"name": "rack-box", "backend": "ssh", "address": AT["Rack"], "port": 22, "owner": "ada",
                     "host_key": was["options"]["host_key"]})
    else:
        H.save_host({"host_key": _key()} if then == "its key" else {"port": 2222}, was["id"])
    no = yard.go(plan, card=card)
    assert no["exit_code"] == 1 and "The way in to “Rack” is not what it was" in no["output"] and yard.rack.heard == [] and not f.exists()
    done = yard.go(plan)
    assert done["exit_code"] == 0, "a card made now is for that way in"
    # And so is putting it back.
    H.save_host({"host_key": _key()}, H.load_by_name("rack-box")["id"])
    from src.infra import InfraRefused
    with pytest.raises(InfraRefused, match="is not what it was"):
        asyncio.run(P.put_back("ada", done["infra_plan"]))
    assert f.exists()


def test_a_plan_kept_from_before_the_way_in_was_sealed_still_goes_back(yard):  # noqa: F811
    from core.database import InfraPlan
    f = yard.rack.dir / "a"
    done = yard.go({"title": "x", "steps": [{"on": "Rack", "do": f"touch {f}", "undo": f"rm {f}"}]})
    row = yard.db.query(InfraPlan).one()
    card = json.loads(row.card)
    row.card = json.dumps({**card, "targets": [t[:3] for t in card["targets"]]})
    yard.db.commit()
    assert "put back" in asyncio.run(P.put_back("ada", done["infra_plan"])) and not f.exists()


@pytest.mark.parametrize("undo,idle", [
    ("date -s 12:00", False), ("true", True), (":", True), ("echo nothing to undo", True), ("ufw status; exit 0", False), ("cat /etc/hosts 2>&1 | head -3", True),
    ("systemctl status ssh >/dev/null || true", True), ("GET /api/rules", True),
    ("echo x > /etc/y", False), ("cat a | tee b", False), ("echo $(rm x)", False), ("systemctl reload ssh", False), ("echo 'it isn", False),
    ("ufw delete allow 80", False), ("{ rm x; }", False), ("DELETE /api/rules/7", False),
])
def test_an_undo_that_changes_nothing_is_none(undo, idle):
    risky = {"on": "Rack", "do": "ufw allow 80", "undo": undo}
    if undo.startswith(("GET", "DELETE")):
        risky = {"on": "Rack", "request": "POST /api/firewall/rules", "body": {}, "undo": undo}
    if idle:
        with pytest.raises(P.PlanRefused, match="would put nothing back"):
            P.parse({"title": "x", "steps": [risky]})
        # Where none is needed it is left out, so the card says there is no way back.
        assert "undo" not in P.parse({"title": "x", "steps": [{"on": "Rack", "do": "touch a", "undo": undo}]})["steps"][0]
    else:
        assert P.parse({"title": "x", "steps": [risky]})["steps"][0]["undo"]


@pytest.mark.parametrize("check,proves", [
    ({"do": "true"}, False), ({"do": "systemctl is-active web || true"}, False), ({"do": "test -e /a; echo done"}, False),
    ({"do": "echo up", "expect": "up"}, False), ({"do": "test -e /a; echo ok", "expect": "ok"}, False),
    ({"do": "test -e /a && echo ok", "expect": "ok"}, True), ({"do": "ss -ltn | grep -q :80"}, True), ({"do": "systemctl is-active web"}, True),
    ({"do": "ss -ltn || true", "expect": ":80"}, True), ({"do": "cat /a; echo; cat /b", "expect": "x"}, True), ({"do": "test -e /a || exit 1"}, True),
    ({"do": "test -f /a && echo yes || echo no", "expect": "yes"}, True), ({"do": "[ -e /a ] && echo there || echo gone", "expect": "there"}, True),
    ({"do": "systemctl is-active web; echo done", "expect": "active"}, True), ({"do": "ip addr show eth0; echo", "expect": "eth0"}, True),
    ({"do": "grep -c 0 /a; echo $?", "expect": "0"}, True), ({"do": "! ss -ltn | grep 5432"}, True), ({"do": "true && echo ok", "expect": "ok"}, False),
    ({"do": "curl -fsS http://localhost/health | grep ok"}, True), ({"do": "test -e /a; echo a; echo b", "expect": "b"}, False),
    ({"do": "for i in 1 2; do curl -f x && exit 0; done; exit 1"}, True),
])
def test_a_check_that_always_passes_is_none(check, proves):
    plan = {"title": "x", "steps": [{"on": "Rack", "do": "touch a"}], "check": [{"on": "Rack", **check}]}
    if proves:
        assert P.parse(plan)["check"][0]["do"] == check["do"]
    else:
        with pytest.raises(P.PlanRefused, match="proves nothing"):
            P.parse(plan)


def test_a_check_reads_the_whole_answer_and_no_opposite_for_the_word(yard):  # noqa: F811
    d = yard.rack.dir
    (d / "long").write_text("a line\n" * 900 + "READY\n")
    (d / "state").write_text("inactive\n")
    yard.api.answer = lambda method, path, body: (200, {"rows": ["x" * 40] * 200, "last": "READY"})
    step = {"on": "Rack", "do": f"touch {d}/a", "undo": f"rm {d}/a"}
    good = {"title": "x", "steps": [step], "check": [{"on": "Rack", "do": f"cat {d}/long", "expect": "READY"},
                                                     {"on": "Edge", "request": "GET /api/x", "expect": "READY"}]}
    assert ", which must say “READY”" in yard.card(good)["checks"][0]
    out = yard.go(good)
    assert out["exit_code"] == 0, out["output"][-300:]
    assert len(out["output"]) < 12_000, "it is still said in short"
    out = yard.go({"title": "x", "steps": [step], "check": [{"on": "Rack", "do": f"cat {d}/state", "expect": "active"}]})
    assert out["exit_code"] == 1 and "It does not say “active”" in out["output"]


@pytest.mark.parametrize("text,expect,said", [
    ("inactive", "active", False), ("Up 2 hours (unhealthy)", "healthy", False), ("State: active (running)", "Active", True),
    ("服务状态正常", "正常", True), ("vlan30 up", "30", True), ('{"id":7}', '"id":7', True), ("two\n  words", "two words", True), ("anything", "", False),
])
def test_what_an_answer_holds(text, expect, said):
    assert R.holds(text, expect) is said


@pytest.mark.parametrize("text,seen", [("touch a\ufe0f", False), ("touch a\U000e0101", False), ("say ⚠\ufe0f now", True), ("touch é", True), ("touch a", True)])
def test_a_letter_that_only_shapes_another_is_not_seen(text, seen):
    assert R.unseen(text) is not seen


@pytest.mark.parametrize("command", [
    "networkctl down eth0", "systemctl stop tailscaled", "pct set 101 -net0 name=eth0", "sysctl -w net.ipv4.ip_forward=0", "pfctl -d",
    "ethtool -s eth0 speed 100", "tc qdisc add dev eth0 root netem loss 100%", "dhclient -r eth0", "sed -i s/a/b/ /etc/hosts.deny",
    "systemctl stop pantheon-runner", "systemctl restart openvpn@site", "vtysh -c 'conf t'", "usermod -L pantheon-change",
    "rm /etc/sudoers.d/pantheon-change", "modprobe -r e1000e", "systemctl isolate rescue.target", "service network restart",
    "rc-service net.eth0 stop", "conntrack -F",
])
def test_what_can_cut_the_way_in_needs_a_way_back(command):
    with pytest.raises(P.PlanRefused, match="touches the network or the way in"):
        P.parse({"title": "x", "steps": [{"on": "Rack", "do": command}]})


@pytest.mark.parametrize("command", ["systemctl restart postgresql", "touch /srv/network-notes.txt", "apt-get install -y nginx", "docker compose up -d",
                                     "mkdir -p /srv/net", "systemctl isolated-thing", "cp a.tc b", "sysctl -w vm.swappiness=10"])
def test_what_does_not_touch_it_needs_none(command):
    assert P.parse({"title": "x", "steps": [{"on": "Rack", "do": command}]})


@pytest.mark.parametrize("look", [
    "resolvectl query example.com", "resolvectl status | grep 1.1.1.1", "networkctl status eth0", "sysctl net.ipv4.ip_forward",
    "sysctl -n net.ipv4.ip_forward | grep 1", "ethtool eth0", "ethtool -i eth0", "tc qdisc show dev eth0", "tc -s qdisc", "conntrack -L | wc -l",
    "vtysh -c 'show ip bgp summary'", "pgrep openvpn", "journalctl -u openvpn@site -n 20", "pfctl -s rules", "service openvpn status",
    "cat /proc/sys/net/ipv4/ip_forward | grep 1", "ps aux | grep dhclient",
])
def test_asking_the_network_something_is_a_look(look):
    assert P.parse({"title": "x", "steps": [{"on": "Rack", "do": "touch a"}], "check": [{"on": "Rack", "do": look}]})["check"][0]["do"] == look


@pytest.mark.parametrize("command", [
    "sysctl net.ipv4.ip_forward=0", "vtysh -c 'show ip bgp' -c 'conf t'", "resolvectl dns eth0 1.1.1.1", "resolvectl status; networkctl down eth0",
    "ethtool -s eth0 speed 100", "tc qdisc del dev eth0 root", "conntrack -D -s 10.0.0.1", "sysctl -p /etc/sysctl.d/net.ipv4.conf",
    "echo $(networkctl down eth0)", "journalctl --vacuum-time=1s; systemctl stop openvpn", "pfctl -sr; pfctl -d",
])
def test_what_changes_the_network_is_no_check(command):
    with pytest.raises(P.PlanRefused, match="would change something"):
        P.parse({"title": "x", "steps": [{"on": "Rack", "do": "touch a"}], "check": [{"on": "Rack", "do": command}]})


@pytest.mark.parametrize("command,several", [
    ("cd /opt/app && docker compose up -d", False), ("useradd -c 'A & B (C)' x", False), ("export A=1; make install", False),
    ("useradd x && mkdir /srv/x", True), ("rm a; rm b", True), ("test -f a && cp a b", False),
])
def test_only_two_changes_in_one_command_can_leave_half_of_it(command, several):
    assert P._several(command) is several


def test_a_card_says_how_many_more_it_did_not_name():
    names = [f"n{i}" for i in range(P.TOUCHES_MAX + 3)]
    assert P._named(names)[-1] == "and 3 more, not named here" and P._named(names[:3]) == names[:3]


@pytest.mark.skipif(not shutil.which("node"), reason="node draws the card")
@pytest.mark.parametrize("row,words", [
    ({"state": "done", "back": "running"}, "being put back"), ({"state": "done", "back": "unknown"}, "not known if it was put back"),
    ({"state": "done", "back": "done"}, "put back"), ({"state": "done", "back": "failed"}, "could not be put back"),
    ({"state": "unknown"}, "not known if it ran"),
])
def test_a_step_is_drawn_as_what_is_known_of_it(row, words):
    script = "const { stepState } = await import(process.argv[1]); console.log(stepState({ results: [JSON.parse(process.argv[2])] }, 1).word);"
    page = Path(__file__).resolve().parents[1] / "static/js/infraPlan.js"
    done = subprocess.run(["node", "--input-type=module", "-e", script, page.as_uri(), json.dumps({"step": 1, **row})],
                          capture_output=True, text=True, timeout=60)
    assert done.stdout.strip() == words, done.stderr
