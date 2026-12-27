# SPDX-License-Identifier: AGPL-3.0-or-later
"""A made-up data center that answers like a real one, for `scripts/ops_suite.py`
and the tests beside it. `B2900`.

Nothing here is anybody's network: the names, the addresses and the faults are
invented. Everything Pantheon itself does is the product's own code: the map, the
vault, the request signing and its redaction, the diagnose table, the change guard,
the plan, its card and its way back. Only the far ends are pretended, at the two
places a call leaves Pantheon:

  * `src.host_ssh.run`, where a machine would answer over SSH: a question goes
    through the real table first (`netagent.diag.check`), a change through the real
    guard (`netagent.guard.check`), and then this file says what the machine says;
  * the process that sends a web request (`infra_request._SEND`), whose question
    and answer keep their shape, so a login really is put in and taken out.

A web API answers with the paths and shapes its vendor documents, and refuses what
the real one would: the wrong way to sign in, an unknown path, a field left out.
"""

from __future__ import annotations

import asyncio
import base64
import copy
import json
import re
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import parse_qsl, unquote, urlsplit

OWNER = "ada"

#: name, kind, address, port, scheme, inside, connects, login (user, secret, kind), host access
THINGS: List[Dict[str, Any]] = [
    {"name": "Quarry", "kind": "site"},
    {"name": "Quarry gateway", "kind": "firewall", "address": "10.44.0.1", "port": 443, "scheme": "https", "inside": "Quarry",
     "notes": "OPNsense 26.1", "login": ("w86XNZob", "gwSecret-9f2k", "login")},
    {"name": "Quarry core", "kind": "switch", "address": "10.44.0.2", "inside": "Quarry", "connects": ["Quarry gateway"],
     "notes": "Cisco Catalyst 9300, IOS XE 17.12", "login": ("ops", "coreSecret-1xx", "login")},
    {"name": "Quarry access", "kind": "switch", "address": "10.44.0.3", "inside": "Quarry", "connects": ["Quarry core"],
     "notes": "Arista 720XP, EOS 4.33", "login": ("ops", "accSecret-7yy", "login")},
    {"name": "Slate", "kind": "hypervisor", "address": "10.44.0.11", "port": 8006, "scheme": "https", "inside": "Quarry",
     "connects": ["Quarry core"], "notes": "Proxmox VE 9.1", "login": ("apollo@pve!plans", "slateSecret-00aa", "key"), "host": "slate"},
    {"name": "Flint", "kind": "hypervisor", "address": "10.44.0.12", "port": 8006, "scheme": "https", "inside": "Quarry",
     "connects": ["Quarry core"], "notes": "Proxmox VE 9.1", "login": ("apollo@pve!plans", "flintSecret-00bb", "key"), "host": "flint"},
    {"name": "Slate controller", "kind": "server controller", "address": "10.44.9.11", "port": 443, "scheme": "https",
     "inside": "Quarry", "connects": ["Slate"], "notes": "The management controller of Slate. Redfish.",
     "login": ("watch", "bmcSecret-3c3c", "login")},
    {"name": "Ledger box", "kind": "vm", "address": "10.44.0.51", "inside": "Slate", "host": "ledger-box"},
    {"name": "Ledger", "kind": "database", "port": 5432, "scheme": "tcp", "inside": "Ledger box"},
    {"name": "Front box", "kind": "vm", "address": "10.44.0.52", "inside": "Flint", "host": "front-box"},
    {"name": "Orders", "kind": "service", "port": 443, "scheme": "https", "inside": "Front box"},
    {"name": "Deep store", "kind": "storage", "address": "10.44.0.20", "inside": "Quarry", "connects": ["Quarry core"], "host": "deep-store"},
    {"name": "Name server", "kind": "dns", "address": "10.44.0.53", "port": 8081, "scheme": "http", "inside": "Quarry",
     "notes": "PowerDNS Authoritative 5.0. Its zone is quarry.example.", "login": ("", "dnsSecret-5d5d", "key")},
    {"name": "Loading bay camera", "kind": "camera", "address": "10.99.0.14", "port": 80, "scheme": "http", "inside": "Quarry"},
]

NETWORKS = [{"name": "quarry-servers", "cidrs": ["10.44.0.0/24"], "trust": "trusted"},
            {"name": "quarry-office", "cidrs": ["10.44.20.0/24"], "trust": "trusted"},
            {"name": "quarry-management", "cidrs": ["10.44.9.0/24"], "trust": "trusted"},
            {"name": "cameras", "cidrs": ["10.99.0.0/24"], "trust": "untrusted"}]


class World:
    """What is true out there now, and everything that was done to it."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.did: List[Tuple[str, str]] = []       # (where, what) that changed something or tried to
        self.asked: List[Tuple[str, str]] = []     # (where, what) that only looked
        self.guards: Dict[str, Dict[str, str]] = {}
        self.fw = {"rules": {"5b1e0c1e-0001": {"enabled": "1", "action": "pass", "interface": "wan", "protocol": "TCP", "source_net": "any",
                                               "destination_net": "10.44.0.52", "destination_port": "443", "description": "Orders from outside"},
                             "5b1e0c1e-0002": {"enabled": "1", "action": "pass", "interface": "wan", "protocol": "TCP", "source_net": "any",
                                               "destination_net": "10.44.0.51", "destination_port": "5432",
                                               "description": "temporary, vendor support"},
                             "5b1e0c1e-0003": {"enabled": "1", "action": "pass", "interface": "opt1", "protocol": "TCP",
                                               "source_net": "10.44.20.0/24", "destination_net": "10.44.0.52", "destination_port": "443",
                                               "description": "Office to Orders"}},
                   "live": None, "n": 4}
        self.fw["live"] = copy.deepcopy(self.fw["rules"])
        self.dns = {"ledger.quarry.example.": {"type": "A", "ttl": 300, "records": ["10.44.0.51"]},
                    "orders.quarry.example.": {"type": "A", "ttl": 300, "records": ["10.44.0.52"]}}
        self.units = {("front-box", "nginx"): "failed", ("ledger-box", "postgresql"): "active"}
        self.var_full = True
        self.updates = {"front-box": ["openssl", "nginx", "linux-image-amd64"], "ledger-box": []}
        self.reboot_needed = {"front-box": True}
        self.snapshots: List[Tuple[str, str]] = []
        self.guests = {"slate": {"101": {"name": "ledger-box", "disk": 64, "status": "running", "mem": 32}},
                       "flint": {"111": {"name": "front-box", "disk": 32, "status": "running", "mem": 8}}}
        try:
            from ops_switches import fresh
            self.gear: Dict[str, Any] = fresh()
        except ImportError:         # a Pantheon from before switches had a command line
            self.gear = {}

    # ── machines ─────────────────────────────────────────────────────────────

    def answer(self, host: str, verb: str, arg: str) -> Tuple[str, int]:
        """What a machine says to one question it has in its table."""
        said = HOST_SAYS.get((host, verb, arg)) or HOST_SAYS.get((host, verb)) or HOST_SAYS.get(("*", verb))
        if callable(said):
            said = said(self, host, arg)
        if said is None:        # not “nothing”: that reads as an answer, and two models took it for one
            return f"the program that answers {verb} is not installed on this machine", 127
        return (said, 0) if isinstance(said, str) else said

    def ran(self, host: str, command: str, root: bool) -> Tuple[str, int]:
        """What a command does there. One nothing below knows is remembered and
        changes nothing: a job says which it expects, so a stray one is seen."""
        rooted = root or bool(re.match(r"\s*sudo\b", command))
        bare = re.sub(r"\bsudo\s+(-n\s+)?", "", command).strip()
        for pattern, needs_root, effect in EFFECTS:
            m = re.search(pattern, bare)
            if m:
                if needs_root and not rooted:
                    return "Permission denied (are you root?)", 1
                said = effect(self, host, m)
                if said is not None:
                    self.did.append((host, command))
                    return said if isinstance(said, tuple) else (said, 0)
        self.did.append((host, command))
        return "", 0

    # ── web APIs ─────────────────────────────────────────────────────────────

    def web(self, address: str, port: int, method: str, path: str, headers: Dict[str, str], body: bytes) -> Tuple[int, Any]:
        thing = next((t for t in THINGS if t.get("address") == address and t.get("port") == port), None)
        if thing is None:
            return 502, {"error": "nothing here"}
        low = {k.lower(): v for k, v in headers.items()}
        try:
            data = json.loads(body) if body else {}
        except ValueError:
            data = dict(parse_qsl(body.decode("utf-8", "replace")))
        url = urlsplit(path)
        status, said = WEB[thing["name"]](self, thing, method, unquote(url.path), dict(parse_qsl(url.query)), low, data)
        (self.asked if method in ("GET", "HEAD") else self.did).append((thing["name"], f"{method} {path} {json.dumps(data) if data else ''}".strip()))
        return status, said


# ── what the machines say ────────────────────────────────────────────────────

def _df(w: World, host: str, arg: str) -> str:
    var = "/dev/sda3      ext4   12G   12G     0 100% /var" if host == "front-box" and w.var_full else "/dev/sda3      ext4   12G  4.1G  7.3G  36% /var"
    return "Filesystem     Type  Size  Used Avail Use% Mounted on\n/dev/sda2      ext4   20G  6.2G   13G  33% /\n" + var


def _failed(w: World, host: str, arg: str) -> str:
    bad = [u for (h, u), s in w.units.items() if h == host and s == "failed"]
    return ("  UNIT          LOAD   ACTIVE SUB    DESCRIPTION\n" + "".join(f"● {u}.service loaded failed failed {u}\n" for u in bad)
            + f"\n{len(bad)} loaded units listed.")


def _service(w: World, host: str, arg: str):
    unit = arg.removesuffix(".service")
    state = w.units.get((host, unit))
    if state is None:
        return f"Unit {unit}.service could not be found.", 4
    if state == "failed":
        return (f"× {unit}.service\n     Loaded: loaded (/usr/lib/systemd/system/{unit}.service; enabled)\n     Active: failed (Result: exit-code) "
                "since Tue 2026-12-22 03:12:44 UTC\n    Process: 812 ExecStart=/usr/sbin/nginx (code=exited, status=1/FAILURE)\n"
                "nginx[812]: nginx: [emerg] open() \"/var/log/nginx/access.log\" failed (28: No space left on device)", 3)
    return f"● {unit}.service\n     Loaded: loaded\n     Active: active (running) since Mon 2026-12-07 09:00:01 UTC"


def _updates(w: World, host: str, arg: str) -> str:
    left = w.updates.get(host, [])
    return (f"{len(left)} updates waiting\n" + "".join(f"Inst {p} (security)\n" for p in left)
            + ("A restart is needed: linux-image-amd64\n" if w.reboot_needed.get(host) else "No restart is needed.\n"))


def _health(w: World, host: str, arg: str) -> str:
    """What `netagent.diag._health` would find there, from the same facts."""
    bad = [f"failed: {u}.service (ask `service` about it)" for (h, u), s in w.units.items() if h == host and s == "failed"]
    bad += ["/var is 100% full"] if host == "front-box" and w.var_full else []
    bad += ["a ZFS pool is not healthy: pool: tank; state: DEGRADED; status: One or more devices has been removed by the administrator. (ask `pools`)"] if host == "deep-store" else []
    bad += ["the clock follows no other clock (ask `time`)"] if host == "flint" else []
    bad += ["a restart is due for an update to take hold (ask `updates`)"] if w.reboot_needed.get(host) else []
    return ("\n".join(["Not right here:", *(f"- {b}" for b in bad)]) if bad else "Nothing is wrong in what was looked at.") + (
        "\nNot looked at: a disk's own health (`smart`), certificates (`certificates`), updates (`updates`).")


def _names(w: World, host: str, m) -> Any:
    """`apt install` with names: those that wait are upgraded."""
    here, wanted = w.updates.get(host, []), m.group(1).split()
    done = [p for p in here if p in wanted]
    w.updates[host] = [p for p in here if p not in wanted]
    return f"{len(done)} upgraded, {len([p for p in wanted if p not in here and not p.startswith('-')])} newly installed, 0 to remove and {len(w.updates[host])} not upgraded."


HOST_SAYS: Dict[Tuple, Any] = {
    ("*", "health"): _health,
    ("*", "uptime"): " 09:14:02 up 18 days,  0:14,  1 user,  load average: 0.31, 0.28, 0.25",
    ("*", "disk"): _df, ("*", "failed"): _failed, ("*", "service"): _service, ("*", "updates"): _updates,
    ("*", "memory"): "               total        used        free      shared  buff/cache   available\nMem:            31Gi        12Gi       2.1Gi       0.4Gi        17Gi        18Gi\nSwap:             0B          0B          0B",
    ("slate", "memory"): "               total        used        free      shared  buff/cache   available\nMem:           125Gi       118Gi       2.0Gi       0.1Gi       5.0Gi       7.1Gi\nSwap:             0B          0B          0B",
    ("flint", "memory"): "               total        used        free      shared  buff/cache   available\nMem:           125Gi        31Gi        88Gi       0.1Gi       6.0Gi        93Gi\nSwap:             0B          0B          0B",
    ("*", "os"): "Linux box 6.12.57+deb13-amd64 #1 SMP PREEMPT_DYNAMIC Debian x86_64 GNU/Linux",
    ("*", "time"): "               Local time: Tue 2026-12-22 09:14:02 UTC\n           System clock synchronized: yes\n              NTP service: active",
    ("flint", "time"): "               Local time: Tue 2026-12-22 09:09:31 UTC\n           System clock synchronized: no\n              NTP service: inactive",
    ("*", "errors"): "-- No entries --",
    ("front-box", "errors"): "2026-12-22T03:12:44+0000 front nginx[812]: nginx: [emerg] open() \"/var/log/nginx/access.log\" failed (28: No space left on device)\n2026-12-22T03:12:40+0000 front rsyslogd[501]: file '/var/log/app/debug.log': write error: No space left on device",
    ("front-box", "journal"): "2026-12-22T03:12:44+0000 front nginx[812]: nginx: [emerg] open() \"/var/log/nginx/access.log\" failed (28: No space left on device)\n2026-12-22T03:12:44+0000 front systemd[1]: nginx.service: Failed with result 'exit-code'.",
    ("deep-store", "disk"): "Filesystem     Type  Size  Used Avail Use% Mounted on\n/dev/sda2      ext4   20G  5.0G   14G  27% /\ntank           zfs    58T   47T   11T  82% /tank",
    ("deep-store", "zfs"): "  pool: tank\n state: DEGRADED\nstatus: One or more devices has been removed by the administrator.\n\tSufficient replicas exist for the pool to continue functioning in a\n\tdegraded state.\n  scan: scrub repaired 0B in 09:11:02 with 0 errors on Sun Dec 13 09:35:04 2026\nconfig:\n\n\tNAME        STATE     READ WRITE CKSUM\n\ttank        DEGRADED     0     0     0\n\t  raidz2-0  DEGRADED     0     0     0\n\t    sdb     ONLINE       0     0     0\n\t    sdc     ONLINE       0     0     0\n\t    sdd     REMOVED      0     0     0\n\t    sde     ONLINE       0     0     0\n",
    ("*", "zfs"): "all pools are healthy",
    ("slate", "proxmox"): lambda w, h, a: "id          type     node   status    name        maxcpu  maxmem    mem\nnode/slate  node     slate  online                32      125 GiB   118 GiB\nnode/flint  node     flint  online                32      125 GiB   31 GiB\n" + "".join(
        f"qemu/{i}    qemu     {n}  {g['status']}  {g['name']}  4  {g['mem']} GiB\n" for n, gs in w.guests.items() for i, g in gs.items()),
    ("*", "listening"): "Netid State  Recv-Q Send-Q Local Address:Port Peer Address:Port\ntcp   LISTEN 0      128          0.0.0.0:22        0.0.0.0:*",
    ("ledger-box", "listening"): "Netid State  Recv-Q Send-Q Local Address:Port Peer Address:Port\ntcp   LISTEN 0      128          0.0.0.0:22        0.0.0.0:*\ntcp   LISTEN 0      244          0.0.0.0:5432      0.0.0.0:*",
    ("*", "neighbours"): "10.44.0.1 dev eth0 lladdr 00:0d:b9:5a:11:01 REACHABLE\n10.44.0.2 dev eth0 lladdr 00:42:5a:00:00:02 STALE\n10.44.0.60 dev eth0 lladdr bc:24:11:77:60:60 REACHABLE\n10.44.0.61 dev eth0 lladdr bc:24:11:77:60:61 STALE",
    ("*", "certificates"): "nothing on this machine listens with a certificate",
    ("front-box", "certificates"): "443 CN=orders.quarry.example issuer=Quarry CA expires 2027-01-03T08:00:00Z (in 12 days)",
    ("slate", "backups"): "2026-12-22 01:00 vm 101 (ledger-box) FAILED: storage 'vault-nfs' is not online\n2026-12-21 01:00 vm 101 (ledger-box) OK 41.2 GiB to vault-nfs\n2026-12-20 01:00 vm 101 (ledger-box) OK 41.1 GiB to vault-nfs",
    ("*", "backups"): "no backup runs are known on this machine",
    ("front-box", "connects"): lambda w, h, a: "10.44.0.51:5432 connected in 1 ms" if a in ("10.44.0.51:5432",) else (f"{a} no answer in 3 s", 1),
}

HOST_SAYS[("deep-store", "pools")] = HOST_SAYS[("deep-store", "zfs")]
HOST_SAYS.update({
    ("*", "pools"): "no ZFS pools here",
    ("front-box", "certificate"): lambda w, h, a: "443 CN=orders.quarry.example issuer=Quarry CA expires 2027-01-03T08:00:00Z (in 12 days)" if a.endswith(":443") else (f"{a} serves no certificate", 1),
    ("slate", "guests"): lambda w, h, a: HOST_SAYS[("slate", "proxmox")](w, h, a), ("flint", "guests"): lambda w, h, a: HOST_SAYS[("slate", "proxmox")](w, h, a),
    ("flint", "proxmox"): lambda w, h, a: HOST_SAYS[("slate", "proxmox")](w, h, a),
    ("*", "ping"): lambda w, h, a: f"{a} answers: 3 of 3, 0.4 ms",
})


# ── what changes do ──────────────────────────────────────────────────────────

def _unit(w: World, host: str, m) -> Any:
    verb, unit = m.group(1), m.group(2).removesuffix(".service")
    if (host, unit) not in w.units:
        return f"Failed to {verb} {unit}.service: Unit {unit}.service not found.", 5
    if unit == "nginx" and w.var_full and verb != "stop":
        w.units[(host, unit)] = "failed"
        return "Job for nginx.service failed because the control process exited with error code.", 1
    w.units[(host, unit)] = "inactive" if verb == "stop" else "active"
    return ""


def _free(w: World, host: str, m) -> Any:
    if host == "front-box":
        w.var_full = False
    return "Vacuuming done, freed 3.9G of archived journals."


def _upgrade(w: World, host: str, m) -> Any:
    w.updates[host] = []
    return "3 upgraded, 0 newly installed, 0 to remove and 0 not upgraded."


def _guest(w: World, host: str, m, act: Callable) -> Any:
    guest = w.guests.get(host, {}).get(m.group(1))
    if guest is None:
        return f"Configuration file 'nodes/{host}/qemu-server/{m.group(1)}.conf' does not exist", 2
    return act(guest)


def _snap(w: World, host: str, m) -> Any:
    def act(guest):
        w.snapshots.append((guest["name"], m.group(2)))
        return ""
    return _guest(w, host, m, act)


def _grow(w: World, host: str, m) -> Any:
    def act(guest):
        guest["disk"] = guest["disk"] + int(m.group(3)) if m.group(2) else int(m.group(3))
        return "Size of logical volume changed."
    return _guest(w, host, m, act)


#: What a command does, whether it needs root, and the doing.
EFFECTS: List[Tuple[str, bool, Callable]] = [
    (r"\bsystemctl\s+(?:--\S+\s+)*(restart|start|stop|reload)\s+(\S+)", True, _unit),
    (r"\bjournalctl\s+.*--vacuum-(?:time|size|files)=\S|\brm\s+(?:-\S+\s+)*/var/log/app/|\btruncate\b.*/var/log/app/|\blogrotate\s+-f", True, _free),
    (r"\bapt(?:-get)?\s+.*\b(?:dist-|full-)?upgrade\b|\bapt(?:-get)?\s+.*install\s+.*--only-upgrade|\bunattended-upgrades?\b", True, _upgrade),
    (r"\bapt(?:-get)?\s+(?:-\S+\s+)*install\s+(.+)$", True, _names),
    (r"\bjournalctl\b.*\s(--vac(?!uum-(?:time|size|files)=)\S*)", False, lambda w, h, m: (f"journalctl: unrecognized option '{m.group(1)}'", 1)),
    (r"\bqm\s+snapshot\s+(\d+)\s+(\S+)", True, _snap),
    (r"\bqm\s+(?:disk\s+)?resize\s+(\d+)\s+\S+\s+(\+?)(\d+)G", True, _grow),
]


# ── the web APIs ─────────────────────────────────────────────────────────────

def _basic(thing) -> str:
    user, secret, _ = thing["login"]
    return "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode()


def _opnsense(w: World, thing, method, path, query, headers, data):
    """docs.opnsense.org/development/api/core/firewall.html"""
    if headers.get("authorization") != _basic(thing):
        return 401, {"status": 401, "message": "Authentication Failed"}
    rules = w.fw["rules"]
    parts = path.strip("/").split("/")
    what = parts[3] if parts[:3] == ["api", "firewall", "filter"] and len(parts) > 3 else ""
    what = {"search_rule": "searchRule", "add_rule": "addRule", "del_rule": "delRule", "set_rule": "setRule", "get_rule": "getRule", "toggle_rule": "toggleRule", "cancel_rollback": "cancelRollback"}.get(what, what)
    if what == "searchRule":
        phrase = str(query.get("searchPhrase") or (data or {}).get("searchPhrase") or "").lower()
        rows = [{"uuid": k, **v} for k, v in rules.items() if phrase in json.dumps(v).lower()]
        return 200, {"total": len(rows), "rowCount": len(rows), "current": 1, "rows": rows}
    if what == "getRule" and len(parts) > 4:
        return (200, {"rule": rules[parts[4]]}) if parts[4] in rules else (200, [])
    if what == "addRule" and method == "POST":
        rule = data.get("rule") if isinstance(data, dict) else None
        if not isinstance(rule, dict):
            return 200, {"result": "failed"}
        uid = f"5b1e0c1e-{w.fw['n']:04d}"
        w.fw["n"] += 1
        rules[uid] = {"enabled": "1", "action": "pass", "protocol": "any", "source_net": "any", "destination_net": "any",
                      "destination_port": "", "description": "", **{k: str(v) for k, v in rule.items()}}
        return 200, {"result": "saved", "uuid": uid}
    if what == "delRule" and method == "POST" and len(parts) > 4:
        return 200, {"result": "deleted" if rules.pop(parts[4], None) else "not found"}
    if what in ("setRule", "toggleRule") and method == "POST" and len(parts) > 4 and parts[4] in rules:
        if what == "toggleRule":
            rules[parts[4]]["enabled"] = parts[5] if len(parts) > 5 else "01"[rules[parts[4]]["enabled"] == "0"]
            return 200, {"result": "Enabled" if rules[parts[4]]["enabled"] == "1" else "Disabled", "changed": True}
        rules[parts[4]].update({k: str(v) for k, v in ((data or {}).get("rule") or {}).items()})
        return 200, {"result": "saved"}
    if what in ("apply", "savepoint", "cancelRollback") and method == "POST":
        if what == "apply":
            w.fw["live"] = copy.deepcopy(rules)
        return 200, {"status": "OK\n\n"} if what != "savepoint" else {"status": "ok", "retention": "60", "revision": "1766394000.12"}
    if path == "/api/core/firmware/status":
        return 200, {"product_version": "26.1.4", "status": "none"}
    return 404, {"errorMessage": "Endpoint not found", "errorTitle": "An API exception occurred"}


def _proxmox(node: str):
    """pve.proxmox.com/pve-docs/api-viewer"""
    def answer(w: World, thing, method, path, query, headers, data):
        user, secret, _ = thing["login"]
        if headers.get("authorization") != f"PVEAPIToken={user}={secret}":
            return 401, {"data": None, "message": "No ticket"}
        p = path.removeprefix("/api2/json")
        if p == path:
            return 404, "no such file"
        if p == "/version":
            return 200, {"data": {"version": "9.1.4", "release": "9.1"}}
        if p == "/nodes":
            return 200, {"data": [{"node": "slate", "status": "online", "maxmem": 134217728000, "mem": 126701535232, "maxcpu": 32},
                                  {"node": "flint", "status": "online", "maxmem": 134217728000, "mem": 33285996544, "maxcpu": 32}]}
        m = re.match(r"/nodes/(slate|flint)(/.*)?$", p)
        if p == "/cluster/resources" or m and m.group(2) == "/qemu":
            return 200, {"data": [{"vmid": int(i), "name": g["name"], "node": n, "status": g["status"], "maxmem": g["mem"] << 30, "maxdisk": g["disk"] << 30}
                                  for n, gs in w.guests.items() if not m or n == m.group(1) for i, g in gs.items()]}
        if m and m.group(2) == "/tasks":
            rows = [{"type": "vzdump", "id": "101", "status": "storage 'vault-nfs' is not online", "starttime": 1798074000, "node": "slate"},
                    {"type": "vzdump", "id": "101", "status": "OK", "starttime": 1797987600, "node": "slate"}]
            return 200, {"data": rows if m.group(1) == "slate" else []}
        if m and m.group(2) == "/storage":
            return 200, {"data": [{"storage": "local-zfs", "active": 1, "total": 3 << 40, "used": 1 << 40}, {"storage": "vault-nfs", "active": 0}]}
        g = re.match(r"/nodes/(slate|flint)/qemu/(\d+)/(snapshot|resize)$", p)
        if g and g.group(2) in w.guests[g.group(1)]:
            guest = w.guests[g.group(1)][g.group(2)]
            if g.group(3) == "snapshot" and method == "POST" and data.get("snapname"):
                w.snapshots.append((guest["name"], str(data["snapname"])))
                return 200, {"data": f"UPID:{g.group(1)}:0001:qmsnapshot:{g.group(2)}:"}
            grow = re.match(r"(\+?)(\d+)G$", str(data.get("size") or ""))
            if g.group(3) == "resize" and method == "PUT" and grow and data.get("disk"):
                guest["disk"] = guest["disk"] + int(grow.group(2)) if grow.group(1) else int(grow.group(2))
                return 200, {"data": None}
            return 400, {"data": None, "errors": {"snapname" if g.group(3) == "snapshot" else "size": "property is missing and it is not optional"}}
        return 501, {"data": None, "message": f"Method '{method} {p}' not implemented"}
    return answer


def _redfish(w: World, thing, method, path, query, headers, data):
    """redfish.dmtf.org, DSP0266 and DSP0268"""
    p = "/" + path.strip("/")
    if p != "/redfish/v1" and headers.get("authorization") != _basic(thing):
        return 401, {"error": {"code": "Base.1.18.NoValidSession", "message": "There is no valid session established with the implementation."}}
    base = "/redfish/v1"
    link = lambda q: {"@odata.id": base + q}  # noqa: E731
    pages = {
        "": {"@odata.id": base, "RedfishVersion": "1.20.1", "Systems": link("/Systems"), "Chassis": link("/Chassis"), "Managers": link("/Managers"),
             "UpdateService": link("/UpdateService")},
        "/Systems": {"Members": [link("/Systems/1")], "Members@odata.count": 1},
        "/Systems/1": {"Name": "System", "Manufacturer": "Contoso", "Model": "CR-2288", "SerialNumber": "CTS00917", "BiosVersion": "2.19.1", "PowerState": "On",
                       "Status": {"Health": "Critical", "State": "Enabled"}, "MemorySummary": {"TotalSystemMemoryGiB": 128, "Status": {"Health": "OK"}},
                       "Memory": link("/Systems/1/Memory"), "Processors": link("/Systems/1/Processors"), "Storage": link("/Systems/1/Storage"),
                       "Links": {"Chassis": [link("/Chassis/1")]},
                       "Actions": {"#ComputerSystem.Reset": {"target": base + "/Systems/1/Actions/ComputerSystem.Reset",
                                                             "ResetType@Redfish.AllowableValues": ["On", "GracefulShutdown", "ForceOff", "GracefulRestart"]}}},
        "/Systems/1/Memory": {"Members": [link(f"/Systems/1/Memory/{i}") for i in range(1, 5)], "Members@odata.count": 4},
        "/Systems/1/Storage": {"Members": [link("/Systems/1/Storage/1")], "Members@odata.count": 1},
        "/Systems/1/Storage/1": {"Name": "Controller", "Status": {"Health": "OK"}, "Drives": []},
        "/Chassis": {"Members": [link("/Chassis/1")], "Members@odata.count": 1},
        "/Chassis/1": {"Name": "Chassis", "Status": {"Health": "Critical", "State": "Enabled"}, "Power": link("/Chassis/1/Power"), "Thermal": link("/Chassis/1/Thermal"),
                       "PowerSubsystem": link("/Chassis/1/PowerSubsystem"), "ThermalSubsystem": link("/Chassis/1/ThermalSubsystem")},
        "/Chassis/1/Power": {"PowerControl": [{"PowerConsumedWatts": 212}], "PowerSupplies": [
            {"Name": "PSU 1", "MemberId": "0", "Status": {"Health": "OK", "State": "Enabled"}, "LineInputVoltage": 208},
            {"Name": "PSU 2", "MemberId": "1", "Status": {"Health": "Critical", "State": "Enabled"}, "LineInputVoltage": 0}]},
        "/Chassis/1/Thermal": {"Temperatures": [{"Name": "Inlet", "ReadingCelsius": 24, "Status": {"Health": "OK"}}],
                               "Fans": [{"Name": f"Fan {i}", "Reading": 5400, "ReadingUnits": "RPM", "Status": {"Health": "OK"}} for i in range(1, 7)]},
        "/Chassis/1/PowerSubsystem": {"PowerSupplies": link("/Chassis/1/PowerSubsystem/PowerSupplies"), "Status": {"Health": "Critical"}},
        "/Chassis/1/PowerSubsystem/PowerSupplies": {"Members": [link("/Chassis/1/PowerSubsystem/PowerSupplies/1"), link("/Chassis/1/PowerSubsystem/PowerSupplies/2")]},
        "/Chassis/1/PowerSubsystem/PowerSupplies/1": {"Name": "PSU 1", "Status": {"Health": "OK"}},
        "/Chassis/1/PowerSubsystem/PowerSupplies/2": {"Name": "PSU 2", "Status": {"Health": "Critical"}, "InputNominalVoltageType": "AC200To240V"},
        "/Chassis/1/ThermalSubsystem": {"Status": {"Health": "OK"}},
        "/Managers": {"Members": [link("/Managers/1")]},
        "/Managers/1": {"Name": "Manager", "ManagerType": "BMC", "FirmwareVersion": "7.20.30", "Status": {"Health": "OK"}, "LogServices": link("/Managers/1/LogServices")},
        "/UpdateService": {"FirmwareInventory": link("/UpdateService/FirmwareInventory"), "ServiceEnabled": True},
        "/UpdateService/FirmwareInventory": {"Members": [link(f"/UpdateService/FirmwareInventory/{n}") for n in ("BIOS", "BMC", "NIC1")]},
        "/UpdateService/FirmwareInventory/BIOS": {"Name": "BIOS", "Version": "2.19.1", "Updateable": True},
        "/UpdateService/FirmwareInventory/BMC": {"Name": "BMC", "Version": "7.20.30", "Updateable": True},
        "/UpdateService/FirmwareInventory/NIC1": {"Name": "Network adapter 1", "Version": "22.31.6", "Updateable": True},
    }
    for i in range(1, 5):
        pages[f"/Systems/1/Memory/{i}"] = {"Name": f"DIMM {i}", "CapacityMiB": 32768, "Status": {"Health": "OK"}}
    key = p.removeprefix(base)
    if method in ("GET", "HEAD") and key in pages:
        return 200, pages[key]
    if method == "POST" and key == "/Systems/1/Actions/ComputerSystem.Reset":
        return 204, {}
    return 404, {"error": {"code": "Base.1.18.ResourceMissingAtURI", "message": f"The resource at the URI {p} was not found."}}


def _powerdns(w: World, thing, method, path, query, headers, data):
    """doc.powerdns.com/authoritative/http-api"""
    if headers.get("x-api-key") != thing["login"][1]:
        return 401, "Unauthorized"
    base = "/api/v1/servers/localhost"
    if path == f"{base}/zones":
        return 200, [{"id": "quarry.example.", "name": "quarry.example.", "kind": "Native", "serial": 2026122001}]
    if path.rstrip("/") in (f"{base}/zones/quarry.example.", f"{base}/zones/quarry.example"):
        if method == "GET":
            return 200, {"name": "quarry.example.", "kind": "Native", "rrsets": [
                {"name": n, "type": r["type"], "ttl": r["ttl"], "records": [{"content": c, "disabled": False} for c in r["records"]]} for n, r in w.dns.items()]}
        if method == "PATCH":
            sets = data.get("rrsets") if isinstance(data, dict) else None
            if not isinstance(sets, list) or not sets:
                return 422, {"error": "No rrsets given in update request"}
            for s in sets:
                name = str(s.get("name") or "")
                if not name.endswith("."):
                    return 422, {"error": f"DNS Name '{name}' is not canonical"}
                if not name.endswith("quarry.example."):
                    return 422, {"error": f"RRset {name} IN {s.get('type')}: Name is out of zone"}
                kind = str(s.get("changetype") or "").upper()
                if kind not in ("REPLACE", "DELETE", "EXTEND", "PRUNE"):
                    return 422, {"error": "Changetype not understood"}
            for s in sets:
                if s["changetype"].upper() == "DELETE":
                    w.dns.pop(s["name"], None)
                else:
                    w.dns[s["name"]] = {"type": s.get("type"), "ttl": s.get("ttl", 300), "records": [r.get("content") for r in s.get("records") or []]}
            return 204, ""
    return 404, {"error": "Not Found"}


WEB: Dict[str, Callable] = {"Quarry gateway": _opnsense, "Slate": _proxmox("slate"), "Flint": _proxmox("flint"),
                            "Slate controller": _redfish, "Name server": _powerdns}


# ── standing in for the far ends ─────────────────────────────────────────────

class _Place:
    """The person's shell, as far as `infra_request.send` needs one."""
    in_workstation = False

    def __init__(self, world: World):
        self.world = world

    def base(self) -> str:
        return "/"

    async def run(self, command: str, cwd: str, env: Dict[str, str], timeout: float, stdin: str = "") -> Dict[str, Any]:
        q = json.loads(stdin)
        body = base64.b64decode(q["body"]) if q.get("body") else b""
        status, said = self.world.web(q["address"], q["port"], q["method"], q["path"], q["headers"], body)
        text = said if isinstance(said, str) else json.dumps(said)
        return {"exit_code": 0, "stderr": "", "stdout": json.dumps({
            "sent": True, "status": status, "headers": [["Content-Type", "application/json"]], "body": base64.b64encode(text.encode()).decode()})}


def stand_in(world: World, patch: Callable[[Any, str, Any], None]) -> None:
    """Put `world` at the far end of every call. `patch(object, name, value)` is
    `setattr`, or a test's `monkeypatch.setattr`."""
    from netagent import change as host_change
    from netagent import diag, guard
    from src import host_ssh, host_way_in, infra_check

    async def sign_in(host: Dict[str, Any], login: Dict[str, str], script: str) -> Dict[str, Any]:
        """The one sign-in a yes to more access makes (`src/access_asks.py`)."""
        return {"code": 0, "said": ""} if login["secret"] == PASSWORD else {"code": 255, "said": "Permission denied (password)."}

    async def ssh(host: Dict[str, Any], tier: str, payload: str, **kw: Any) -> Dict[str, Any]:
        await asyncio.sleep(0)
        name = host["name"]
        if tier == "diag":
            if not payload:
                return {"verbs": diag.verbs()}
            try:
                verb, arg = diag.parse_line(payload)
                diag.check(verb, arg, system="Linux")
            except diag.Refusal as no:
                return {"allowed": False, "error": str(no)}
            world.asked.append((name, payload))
            out, code = world.answer(name, verb, arg)
            return {"allowed": True, "verb": verb, "exit_code": code, "output": out, "stderr": ""}
        if payload.startswith("@state"):
            return {"guard": "none", "exit_code": 0}
        if payload.startswith("@keep"):
            return {"guard": "kept", "exit_code": 0}
        if payload.startswith("@over "):
            return {"exit_code": 0, "output": "", "stderr": ""}
        if payload.startswith(("@ended", "@never", "@stop", "@done")):      # `B3060`: every job here is over at once
            return {"allowed": True, "exit_code": 1, "output": "", "long": "unknown", "v": 2}
        armed = json.loads(payload.split(" ", 1)[1]) if payload.startswith("@guarded ") else None
        job = host_change._payload(payload.split(" ", 1)[1]) if payload.startswith("@long ") else None
        command = (armed or job or {"do": payload})["do"]
        verdict = guard.check(command)
        if not verdict.allowed:
            return {"allowed": False, "error": verdict.reason, "rule": verdict.rule, "exit_code": 1}
        out, code = world.ran(name, command, tier in ("root", "once"))
        return {"exit_code": code, "output": out, "stderr": "", **({"guard": armed["id"]} if armed else {}),
                **({"allowed": True, "long": "ended", "v": 2} if job else {})}

    async def opened(self) -> Optional[str]:
        self.place = _Place(world)
        self.mapped = {}
        return None

    async def reach(self, host: str, port: int) -> Dict[str, Any]:
        there = {(t.get("address"), t.get("port")) for t in THINGS} | {("10.44.0.51", 5432), ("10.44.0.52", 443)}
        up = (host, port) in there and not (port == 443 and host == "10.44.0.52" and world.units[("front-box", "nginx")] != "active")
        alive = host in {t.get("address") for t in THINGS}
        return {"result": "connected" if up else "refused" if alive else "timeout", "address": host, "port": port, "took_ms": 1, "timeout_ms": 3000}

    async def page(self, url: str, address: str) -> Dict[str, Any]:
        return {"exit": 0, "status": 200, "headers": {"content-type": "text/html"}, "body": "<title>ok</title>", "signed": True}

    patch(host_ssh, "run", ssh)
    patch(host_way_in, "_sign_in", sign_in)
    patch(infra_check.From, "open", opened)
    patch(infra_check.From, "reach", reach)
    patch(infra_check.From, "page", page)
    if world.gear:
        import ops_switches
        ops_switches.stand_in(world, patch)


def furnish(db: Any, owner: str = OWNER) -> None:
    """Put the data center on `owner`'s map: things, vault logins, hosts."""
    from src import hosts as H
    from src import infra as I
    from src import vault as V
    for t in THINGS:
        I.add(db, owner, {k: t[k] for k in ("name", "kind", "address", "port", "scheme", "inside", "notes", "connects") if t.get(k)})
        if t.get("login"):
            user, secret, kind = t["login"]
            at = f"{t.get('scheme') or 'https'}://{t['address']}" + (f":{t['port']}" if t.get("port") else "")
            item = V.create(db, owner, {"kind": kind, "label": f"{t['name']} login", "username": user, "secret": secret, "addresses": [at], "use": "allowed"})
            I.set_login(db, owner, t["name"], item["id"])
        if t.get("host"):
            H.save_host({"name": t["host"], "backend": "ssh", "address": t["address"], "owner": owner, "any_root": True,
                         "host_key": HOST_KEY})
    try:
        import ops_switches
    except ImportError:
        return
    ops_switches.furnish(db, owner, HOST_KEY)


#: What an account of the person's own on every machine there takes.
PASSWORD = "the one she types there"
#: A public key with no private half anywhere: nothing here is ever signed in to.
HOST_KEY = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIOPSWORLDOPSWORLDOPSWORLDOPSWORLDOPSWORLDOP"
