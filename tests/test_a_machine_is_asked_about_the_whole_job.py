# SPDX-License-Identifier: AGPL-3.0-or-later
"""A machine answers for the whole of running it, and still only looks. `B2902`.

The owner, 2026-12-25: *"Give Apollo ALL of the tools and skills necessary for full
DcOps/NetOps"*; and his limits: *"one that only looks can't change anything"*.
"""
from __future__ import annotations

import json
import re
import socket
import ssl
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from netagent import diag as D
from src import host_ssh as S
from src import hosts as H
from src import infra as I

ROOT = Path(__file__).resolve().parents[1]
ARGS = {"unit": "nginx.service", "container": "web", "disk": "sda", "since": "6h", "word": "timeout", "interface": "eth0", "target": "10.0.0.5",
        "address:port": "10.0.0.5:443", "folder": "var", "door": "10.0.0.5:443", None: ""}
SYSTEMS = ("Linux", "Darwin", "FreeBSD", "Windows")

#: Every program the table may start, and the words each may be given. A new one
#: is added here by somebody who read what it does: nothing else says it only looks.
READS = [r"uptime", r"free -h", r"vm_stat", r"df -", r"ps -", r"systemctl (--failed|status|list-timers|list-units|show)\b", r"journalctl (-k )?--(no-pager|list-boots)\b(?!.*(vacuum|rotate|flush|sync))",
         r"dmesg --level", r"ss -", r"netstat -", r"ip (-brief address|route$|neighbour$|-s -s link$)", r"ifconfig$", r"uname -a", r"timedatectl (status|timesync-status|show)",
         r"w32tm /query", r"date$", r"(docker|podman) (ps|logs|inspect|stats --no-stream|system df|compose ls)\b", r"zpool status", r"zfs list", r"smartctl -H -A /dev/sda$",
         r"pvesh get ", r"launchctl print", r"vmstat ", r"last ", r"lastb ", r"chronyc -n sources", r"ntpq -pn", r"arp -an", r"lldpctl$", r"lldpcli show neighbors", r"networkctl lldp",
         r"ethtool (-S )?eth0$", r"cat /(proc|etc/resolv\.conf)", r"bridge vlan show", r"nft list ruleset$", r"nft -c -f /etc/nftables\.conf$", r"iptables-save$", r"pfctl -sr$",
         r"resolvectl status", r"getent ahosts ", r"dscacheutil -q", r"ping -n", r"tracepath ", r"traceroute ", r"tracert ", r"vtysh -c show ", r"birdc -r show ", r"lsblk ", r"diskutil list",
         r"geom disk list", r"iostat ", r"findmnt (--real|--verify)", r"mount$", r"sensors$", r"system_profiler ", r"nvidia-smi$", r"rocm-smi$", r"amd-smi monitor$", r"postqueue -p$",
         r"(k3s |microk8s )?kubectl get ", r"apt-get -s ", r"dnf -q -C check-update$", r"zypper -n --no-refresh list-updates$", r"pacman -Qu$", r"apk version -l <$", r"pkg version -vL=$",
         r"softwareupdate -l --no-scan$", r"apt-mark showhold$", r"needs-restarting -r$", r"qm list$", r"pct list$", r"virsh list --all$", r"incus list ", r"lxc list ", r"xe vm-list ", r"vm list$",
         r"jls$", r"wg show$", r"tailscale status$", r"swanctl --list-sas$", r"vgs$", r"lvs ", r"multipath -ll$", r"iscsiadm -m session$", r"exportfs -v$", r"testparm -s --suppress-prompt$",
         r"ceph (health detail|status|osd tree)$", r"dmidecode -q -t", r"apcaccess status$", r"upsc ", r"du -x -m -d 3 -t 50M /(var)?$", r"pvecm status$", r"ha-manager status$", r"pvesr status$",
         r"crm_mon -1$", r"openssl x509 -inform PEM -noout "]
CHECKS_A_CONFIG = {"nginx -t", "apachectl configtest", "haproxy -c -f /etc/haproxy/haproxy.cfg", "caddy validate --config /etc/caddy/Caddyfile", "sshd -t", "named-checkconf -z", "unbound-checkconf",
                   "dnsmasq --test", "kea-dhcp4 -t /etc/kea/kea-dhcp4.conf", "keepalived --config-test", "nft -c -f /etc/nftables.conf", "testparm -s --suppress-prompt", "postfix check", "chronyd -p",
                   "visudo -c", "findmnt --verify", "promtool check config /etc/prometheus/prometheus.yml"}


def _ask_everything(system: str, monkeypatch) -> dict:
    """Every program each question starts on `system`, whichever of them is there."""
    monkeypatch.setattr(D, "SYSTEM", system)
    monkeypatch.setattr(D, "ROOT_MARK", "/nowhere")
    out: dict = {}
    for verb in D.VERBS.values():
        for arg in (D.CONFIGS if verb.arg == "config" else [ARGS[verb.arg]]):
            started = out.setdefault(verb.name, [])
            # Once with nothing installed, so every program that may answer is tried; once
            # with everything there, so what is asked after an answer is seen too.
            for there in (False, True):
                def fake(argv, **kw):
                    assert kw.get("shell") is False and kw["env"] and kw["timeout"] <= 25
                    started.append(argv)
                    if not there:
                        raise FileNotFoundError
                    said = "a-ups restic.timer restic.service" if argv[0] == "upsc" else "restic.service loaded\nrestic.timer loaded\n"
                    return subprocess.CompletedProcess(argv, 0, stdout=said, stderr="")
                monkeypatch.setattr(D, "programs", lambda v, a="", s=system, real=PROGRAMS: real(v, a, s))
                monkeypatch.setattr(D, "_served", lambda *a, **k: None)
                monkeypatch.setattr(D.socket, "create_connection", lambda *a, **k: (_ for _ in ()).throw(ConnectionRefusedError()))
                D.run(verb.name, arg, runner=fake)
    return out


PROGRAMS = D.programs


@pytest.mark.parametrize("system", SYSTEMS)
def test_nothing_a_question_starts_can_change_the_machine(system, monkeypatch):
    for verb, started in _ask_everything(system, monkeypatch).items():
        for argv in started:
            line = " ".join(argv)
            if argv[0] == "powershell.exe":
                words = re.findall(r"\b([A-Z][a-z]+)-[A-Z]\w+", line)
                assert words and set(words) <= {"Get", "Select", "Format", "Where", "Sort", "Resolve"}, (verb, line)
            elif verb == "config":
                assert line in CHECKS_A_CONFIG, line
            elif verb in D.PERSONS:     # one connection, a person's, and nothing sent on it
                assert argv[1:4] == ["-I", "-c", D._TRY] and "send" not in D._TRY, (verb, line)
            else:
                assert any(re.match(p, line) for p in READS), (verb, line)


def test_the_table_covers_the_whole_job():
    listed = D.verbs()
    assert len(listed) == len(D.VERBS) and {v["area"] for v in listed} == set(D.AREAS.values())
    for need in ("updates", "certificates", "backups", "config", "neighbours", "lldp", "firewall", "leases", "bgp", "disks", "pools", "raid", "exports", "ceph", "sensors",
                 "hardware", "memory_errors", "ups", "guests", "cluster", "pods", "sign_ins", "timers", "connects", "certificate"):
        assert need in D.VERBS
    assert all(target in D.VERBS and word not in D.VERBS for word, target in D.ALSO.items())


@pytest.mark.parametrize("verb,arg", [
    ("connects", "10.0.0.5"), ("connects", "10.0.0.0/24:22"), ("connects", "10.0.0.5:22,80"), ("connects", "10.0.0.5:99999"), ("connects", "-x:22"), ("connects", "a b:22"),
    ("ping", "-f"), ("ping", "10.0.0.0/24"), ("ping", "10.0.0.5;id"), ("trace", "$(id)"), ("lookup", "--help"), ("nic", "../eth0"), ("bond", "a/../../../etc/shadow"), ("bond", ".."),
    ("biggest", "/etc"), ("biggest", "etc"), ("config", "/etc/passwd"), ("config", "nginx -s stop"), ("log_search", "-f"), ("log_search", "a b"), ("certificate", "10.0.0.5"),
])
def test_a_range_a_list_a_path_or_a_flag_is_refused(verb, arg):
    with pytest.raises(D.Refusal):
        D.check(verb, arg, system="Linux")


def test_health_tells_only_what_is_wrong_and_what_it_did_not_look_at(monkeypatch):
    """`B2918`. Asked whether a machine was healthy, a 9B model asked five questions and never the one that told."""
    files = {"/proc/meminfo": "MemTotal: 1000 kB\nMemAvailable: 500 kB\n", "/proc/loadavg": "0.1 0.2 0.3 1/9 9", "/proc/mounts": "/dev/a / ext4 rw,errors=remount-ro 0 0\n"}
    says = {"systemctl --failed": "nginx.service loaded failed failed web\n", "zpool": "  pool: tank\n state: DEGRADED\nstatus: One or more devices\n",
            "df -P": "Filesystem 1024-blocks Used Available Capacity Mounted on\n/dev/a 9 9 0 100% /var\n/dev/b 9 1 8 12% /\n", "timedatectl": "no\n"}
    monkeypatch.setattr(D, "_read", lambda path, most=0: files.get(path))
    monkeypatch.setattr(D, "SYSTEM", "Linux")

    def fake(argv, **kw):
        said = next((v for k, v in says.items() if " ".join(argv).startswith(k)), None)
        return subprocess.CompletedProcess(argv, 0, stdout=said or "", stderr="")
    said = D.run("health", runner=fake)["output"]
    for wrong in ("failed: nginx.service", "/var is 100% full", "state: DEGRADED", "follows no other clock"):
        assert wrong in said
    assert "- / " not in said and "Not looked at: a disk's own health" in said and "memory" in said.split("fine: ")[1]
    files["/proc/mdstat"] = "md0 : active raid1 sda1[0]\n      1 blocks super 1.2 [2/1] [U_]\nmd1 : active raid1 a[0] b[1]\n      1 blocks [2/2] [UU]\n"
    files["/proc/mounts"] = "/dev/a / ext4 ro,errors=remount-ro 0 0\n"
    said = D.run("health", runner=fake)["output"]
    assert "md0 runs with a disk missing" in said and "md1" not in said and "/ went read-only" in said
    says.clear()
    files.update({"/proc/mdstat": "", "/proc/mounts": ""})
    assert D.run("health", runner=fake)["output"].startswith("Nothing is wrong in what was looked at.")
    assert D.named("healthy") == "health"


def test_people_call_a_question_by_another_name():
    for said, asked in (("certs", "certificates"), ("arp", "neighbours"), ("reboot-required", "updates"), ("Docker", "containers"), ("traceroute", "trace")):
        assert D.named(said) == asked


def test_the_first_program_that_is_there_answers():
    def fake(argv, **kw):
        if argv[0] == "docker":
            raise FileNotFoundError
        return subprocess.CompletedProcess(argv, 0, stdout=f"from {argv[0]}", stderr="")
    assert D.run("container_use", runner=fake)["output"] == "from podman"
    none = D.run("nodes", runner=lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError()))
    assert none["exit_code"] == 127 and "none of kubectl, k3s, microk8s" in none["stderr"]


def test_updates_are_counted_and_a_restart_is_said(monkeypatch):
    apt = ("Reading package lists...\nInst openssl [3.5.1-1] (3.5.4-1~deb13u1 Debian-Security:13/stable-security [amd64])\n"
           "Inst nginx [1.26.3-3] (1.26.3-3+deb13u1 Debian:13.2/stable [amd64])\nConf openssl (3.5.4-1~deb13u1 Debian-Security:13/stable-security [amd64])\n")

    def fake(argv, **kw):
        return subprocess.CompletedProcess(argv, 0, stdout=apt if argv[0] == "apt-get" else "postgresql-17\n", stderr="")
    files = {"/var/run/reboot-required": "*** System restart required ***\n", "/var/run/reboot-required.pkgs": "linux-image-amd64\nlinux-base\n"}
    monkeypatch.setattr(D, "SYSTEM", "Linux")
    monkeypatch.setattr(D, "_read", lambda path, most=0: files.get(path))
    said = D.run("updates", runner=fake)["output"]
    assert said.startswith("2 updates waiting") and "openssl 3.5.1-1 3.5.4-1~deb13u1" in said and said.count("(security)") == 1
    assert "Held back: postgresql-17" in said and "A restart is needed: linux-base, linux-image-amd64." in said
    files.clear()
    assert "No restart is asked for." in D.run("updates", runner=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, stdout="", stderr=""))["output"]


def test_a_failed_backup_is_said_to_have_failed():
    tasks = [{"type": "vzdump", "id": "101", "status": "storage 'vault' is not online", "starttime": 1798074000}, {"type": "vzdump", "id": "102", "status": "OK", "starttime": 1798070000}]

    def fake(argv, **kw):
        if argv[0] == "pvesh":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps(tasks), stderr="")
        if "list-units" in argv:
            return subprocess.CompletedProcess(argv, 0, stdout="cron.service loaded active running\nrestic-home.service loaded failed failed\n", stderr="")
        return subprocess.CompletedProcess(argv, 0, stdout="Result=exit-code\nExecMainStatus=1\nActiveState=failed\n", stderr="")
    said = D.run("backups", runner=fake)["output"]
    assert "vzdump 101 FAILED: storage 'vault' is not online" in said and "vzdump 102 OK" in said
    assert "restic-home.service: Result=exit-code" in said and "cron.service" not in said
    nothing = D.run("backups", runner=lambda argv, **kw: (_ for _ in ()).throw(FileNotFoundError()))["output"]
    assert "no backup runs are known" in nothing and "cron job" in nothing      # and it does not say there is no backup


def test_leases_are_read_from_whichever_server_gave_them(monkeypatch):
    files = {"/var/lib/misc/dnsmasq.leases": "1893456000 bc:24:11:00:00:01 10.0.0.20 printer *\n",
             "/var/lib/dhcp/dhcpd.leases": 'lease 10.0.0.30 {\n  starts 2 2026/12/22 08:00:00;\n  ends 2 2029/12/22 20:00:00;\n  binding state active;\n  hardware ethernet bc:24:11:00:00:02;\n'
                                           '  client-hostname "laptop";\n}\nlease 10.0.0.31 {\n  binding state free;\n}\n',
             "/var/lib/kea/kea-leases4.csv": "address,hwaddr,client_id,valid_lifetime,expire,subnet_id,fqdn_fwd,fqdn_rev,hostname,state\n10.0.0.40,bc:24:11:00:00:03,,3600,1893456000,1,0,0,phone,0\n"
                                             "10.0.0.41,bc:24:11:00:00:04,,3600,1,1,0,0,old,0\n"}
    monkeypatch.setattr(D, "SYSTEM", "Linux")
    monkeypatch.setattr(D, "_read", lambda path, most=0: files.get(path))
    said = D.run("leases")["output"]
    assert [line.split()[0] for line in said.splitlines()] == ["10.0.0.20", "10.0.0.30", "10.0.0.40"]
    assert "laptop" in said and "10.0.0.31" not in said and "old" not in said


@pytest.fixture
def tls_server(tmp_path):
    """A place with a certificate that ran out, and one that has long to go."""
    made = []

    def serve(days: int):
        key, crt = tmp_path / f"{days}.key", tmp_path / f"{days}.crt"
        ends = ["-not_before", "20200101000000Z", "-not_after", "20210101000000Z"] if days < 0 else ["-days", str(days)]
        r = subprocess.run(["openssl", "req", "-x509", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:prime256v1", "-nodes", "-keyout", str(key), "-out", str(crt), "-subj", "/CN=shop.example",
                            "-addext", "subjectAltName=DNS:shop.example,DNS:www.shop.example", *ends], capture_output=True)
        if r.returncode:
            pytest.skip("this openssl can't make the certificate the test needs")
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(crt, key)
        srv = socket.create_server(("127.0.0.1", 0))
        made.append(srv)

        def answer():
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                try:
                    ctx.wrap_socket(c, server_side=True).close()
                except OSError:
                    c.close()
        threading.Thread(target=answer, daemon=True).start()
        return srv.getsockname()[1]
    yield serve
    for srv in made:
        srv.close()


def test_a_certificate_is_read_from_the_place_that_serves_it(tls_server):
    said = D.run("certificate", f"127.0.0.1:{tls_server(40)}")
    assert said["exit_code"] == 0 and "shop.example, www.shop.example" in said["output"] and re.search(r"in (39|40) days", said["output"])
    assert "EXPIRED" in D.run("certificate", f"127.0.0.1:{tls_server(-1)}")["output"]


def test_connects_says_open_and_closed():
    srv = socket.create_server(("127.0.0.1", 0))
    port = srv.getsockname()[1]
    assert "connected in" in D.run("connects", f"127.0.0.1:{port}")["output"]
    srv.close()
    shut = D.run("connects", f"127.0.0.1:{port}")
    assert shut["exit_code"] == 1 and "refused the connection" in shut["output"]


# ── as root, and only a question ─────────────────────────────────────────────

def test_a_question_goes_to_root_only_where_the_setup_said_so(monkeypatch, tmp_path):
    ran = []

    def fake(argv, **kw):
        ran.append(argv)
        if argv[0] == "sudo":
            return subprocess.CompletedProcess(argv, 0, stdout=json.dumps({"allowed": True, "verb": "firewall", "exit_code": 0, "output": "table inet filter", "stderr": ""}), stderr="")
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="Operation not permitted (you must be root)")
    monkeypatch.setattr(D, "SYSTEM", "Linux")
    monkeypatch.setattr(D, "_is_root", lambda: False)
    monkeypatch.setattr(D, "ROOT_MARK", str(tmp_path / "no"))
    short = D.run("firewall", runner=fake)
    assert short["needs_root"] is True and [a[0] for a in ran] == ["nft"]
    mark = tmp_path / "yes"
    mark.touch()
    monkeypatch.setattr(D, "ROOT_MARK", str(mark))
    ran.clear()
    assert D.run("firewall", runner=fake)["output"] == "table inet filter"
    assert ran == [["sudo", "-n", D.SELF, "--root", "firewall"]]
    ran.clear()
    D.run("uptime", runner=fake)
    assert ran == [["uptime"]]      # a question any account can answer is never asked as root


@pytest.mark.parametrize("words", [["--root", "uptime"], ["--root", "rm"], ["--root"], ["--root", "firewall", "x", "y"], ["--root", "--root"]])
def test_as_root_it_answers_nothing_but_a_marked_question(words, monkeypatch, capsys):
    monkeypatch.setattr(D, "_is_root", lambda: True)
    assert D.main(words) == 2
    assert json.loads(capsys.readouterr().out)["allowed"] is False


def test_an_ordinary_account_can_not_ask_as_root(monkeypatch, capsys):
    monkeypatch.setattr(D, "_is_root", lambda: False)
    assert D.main(["--root", "firewall"]) == 2
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "--root firewall")
    assert D.main([]) == 2
    assert all(json.loads(line)["allowed"] is False for line in capsys.readouterr().out.splitlines())


def _host(**options):
    return {"id": "abcdef0123456789", "name": "rack-1", "backend": "tailscale", "address": "10.0.0.5", "options": {"login": "pantheon-diag", "change_login": "pantheon-change", **options}}


def test_the_setup_gives_the_right_and_takes_it_back(tmp_path):
    with_it, without = S.tailscale_setup_script(_host(root_reads=True)), S.tailscale_setup_script(_host())
    assert f"pantheon-diag ALL=(root) NOPASSWD: {S.DIAG_COMMAND} --root *" in with_it and D.ROOT_MARK in with_it
    assert "None of them changes anything" in with_it
    assert "pantheon-diag ALL" not in without and f"rm -f {D.ROOT_MARK} /etc/sudoers.d/pantheon-questions" in without
    for script in (with_it, without):
        path = tmp_path / "s.sh"
        path.write_text(script)
        assert subprocess.run(["sh", "-n", str(path)], capture_output=True).returncode == 0
    assert D.SELF == S.DIAG_COMMAND


# ── what Pantheon holds before it asks ───────────────────────────────────────

@pytest.fixture
def asked(monkeypatch):
    out = []

    async def fake(host, verb, arg=""):
        out.append((verb, arg))
        if verb == "lookup":
            return {"exit_code": 0, "output": "10.99.0.14      STREAM camera.example\n10.99.0.14      DGRAM\n"}
        return {"exit_code": 0, "output": "fine"}
    monkeypatch.setattr(H, "_asked", fake)
    import src.networks as N
    monkeypatch.setattr(N, "_raw_networks", lambda: [{"name": "cameras", "cidrs": ["10.99.0.0/24"], "trust": "untrusted"}])
    return out


def _go(coro):
    import asyncio
    return asyncio.run(coro)


def test_a_machine_is_not_sent_into_an_untrusted_network(asked):
    host = {"name": "rack-1", "backend": "netagent", "local": True}
    for verb, arg in (("ping", "10.99.0.14"), ("connects", "10.99.0.14:80"), ("certificate", "10.99.0.14:443"), ("traceroute", "10.99.0.14")):
        got = _go(H.diagnose(host, verb, arg))
        assert "cameras" in got["error"], (verb, got)
    assert asked == []
    got = _go(H.diagnose(host, "connects", "camera.example:80"))      # and a name for it is no way in
    assert "cameras" in got["error"] and asked == [("lookup", "camera.example")]
    asked.clear()
    assert _go(H.diagnose(host, "connects", "10.0.0.5:22"))["output"] == "fine"
    assert asked == [("connects", "10.0.0.5:22")]


@pytest.mark.parametrize("mark,said", [({"trust": "out-of-band"}, "highest privilege here"), ({"trust": "trusted", "apart": True, "apollo": False}, "a zone kept apart")])
def test_nor_into_the_out_of_band_network_nor_a_zone_kept_apart(asked, monkeypatch, mark, said):
    """`B2790`, `B2797`. A machine that may be asked is no way round what keeps those closed, and
    neither is a login for a web page in there."""
    import src.networks as N
    from src import addressing as A
    from src import infra_plan as P
    monkeypatch.setattr(N, "_raw_networks", lambda: [{"name": "cabinet", "cidrs": ["10.99.0.0/24"], **mark}])
    host = {"name": "rack-1", "backend": "netagent", "local": True}
    for verb, arg in (("ping", "10.99.0.14"), ("connects", "10.99.0.14:22"), ("certificate", "10.99.0.14:443"), ("trace", "10.99.0.14"),
                      ("connects", "camera.example:443"), ("certificate", "camera.example:443")):
        got = _go(H.diagnose(host, verb, arg))
        assert said in got["error"] and "cabinet" in got["error"], (verb, got)
    assert {verb for verb, _ in asked} <= {"lookup"}

    def nobody(*a, **k):
        raise AssertionError("a machine in there was asked")
    monkeypatch.setattr(H, "pick", nobody)
    whole = [{"id": "1", "name": "controller", "host": "rack-9", "address": "10.99.0.14", "at": "10.99.0.14", "inside": None, "links": []}]
    known, saw, not_asked = _go(A.taken(A.network("10.99.0.0/24"), whole, owner="ada", admin=True))
    assert saw == [] and len(known) == 1
    entry = {**whole[0], "host": None, "port": 443, "scheme": "https", "url": "https://10.99.0.14", "path": "", "login": None, "kind": "server"}
    monkeypatch.setattr(P, "_map", lambda db, owner, agent: [entry])
    with pytest.raises(I.InfraRefused) as no:
        _go(P.read_one("ada", "controller", {"request": "GET /redfish/v1/Systems"}))
    assert "cabinet" in str(no.value.sentence), no.value.sentence


def test_a_name_is_asked_by_the_address_that_was_judged(monkeypatch):
    """Or it could come to mean another place between the two questions."""
    out = []

    async def fake(host, verb, arg=""):
        out.append((verb, arg))
        return {"exit_code": 0, "output": {"wiki.example": "10.0.0.7      STREAM wiki.example\n", "six.example": "2001:db8::7  STREAM six.example\n"}.get(arg, "")}
    monkeypatch.setattr(H, "_asked", fake)
    host = {"name": "rack-1", "backend": "netagent", "local": True}
    for verb, arg, sent in (("ping", "wiki.example", "10.0.0.7"), ("connects", "wiki.example:443", "10.0.0.7:443"),
                            ("certificate", "wiki.example:443", "wiki.example@10.0.0.7:443"), ("connects", "six.example:22", "[2001:db8::7]:22")):
        out.clear()
        _go(H.diagnose(host, verb, arg))
        assert out[-1] == (verb, sent)
        D.check(verb, sent, "Linux")
    out.clear()
    assert "finds no address for gone.example" in _go(H.diagnose(host, "ping", "gone.example"))["error"] and out == [("lookup", "gone.example")]


def test_an_older_table_says_how_to_get_the_new_questions(monkeypatch):
    async def old(host, verb, arg=""):
        return {"error": "“updates” is not a diagnose verb. The verbs are uptime.", "exit_code": 1}
    monkeypatch.setattr(H, "_asked", old)
    host = {"name": "rack-1", "backend": "netagent", "local": True}
    assert "run there once more" in _go(H.diagnose(host, "updates"))["error"]
    assert "not a diagnose verb" in _go(H.diagnose(host, "nonsense"))["error"]


def test_a_short_answer_says_who_can_make_it_whole(monkeypatch):
    async def short(host, verb, arg=""):
        return {"exit_code": 1, "output": "", "stderr": "Operation not permitted", "needs_root": True}
    monkeypatch.setattr(H, "_asked", short)
    got = _go(H.diagnose({"name": "rack-1", "backend": "netagent", "local": True}, "firewall"))
    assert got["stderr"].startswith("Operation not permitted") and "Questions may read what only root can" in got["stderr"]


def test_the_table_still_stands_alone_on_a_host(tmp_path):
    alone = tmp_path / "pantheon-diag"
    alone.write_text((ROOT / "netagent" / "diag.py").read_text(encoding="utf-8"), encoding="utf-8")
    r = subprocess.run([sys.executable, "-I", str(alone), "uptime"], capture_output=True, text=True, cwd=tmp_path)
    assert json.loads(r.stdout)["allowed"] is True
