# SPDX-License-Identifier: AGPL-3.0-or-later
"""The diagnose tier: named questions a host answers, and nothing else.

`B2660`, phase H1 of the host-access plan (`pantheon/host-access/plan.md`).
The owner, 2026-12-19: *"So that way Apollo can read the telemetry, diagnose
any potential issues flagged, and then triage as needed"*; his go, 2026-12-22:
*"Knock them out"*.

**WHY VERBS AND NOT COMMANDS.** The diagnose tier runs without asking anyone,
so what keeps it read-only has to be on the host, in a table Pantheon cannot
widen — the argument `P17-02` makes for the allowlist and `D-2026-09-11-01`
makes for the guard. A read-only *command* is not a property a string can be
checked for: `journalctl --vacuum-time=1s` starts like a read. A *verb* is: the
caller names one of the questions below and at most one argument, every verb is
a fixed program and fixed flags, the argument is held to a pattern and passed
as one word, and there is no shell to interpret anything. `--vacuum-time` has
nowhere to go.

**THE SAME TABLE FOR EVERY WAY IN.** The network agent answers `GET /diag` from
it (`server.py`), an SSH certificate's forced command runs it (`main()`, reading
`SSH_ORIGINAL_COMMAND`), and the outbound runner will run it. One table, so a
verb means the same thing on every backend (`Law 7`).

**WHAT IT IS NOT.** It does not make the account it runs as unprivileged: that
is the host's account, chosen by whoever set it up. A verb that needs more
(another user's journal, a disk's SMART data, the Docker socket) answers the
host's own refusal, which is the honest answer. Standard library only, and
nothing from Pantheon is imported (`tests/test_the_network_agent_is_its_own_process.py`).

**THE WHOLE JOB, NOT ONLY A BROKEN SERVICE (`B2902`).** The owner, 2026-12-25:
*"Give Apollo ALL of the tools and skills necessary for full DcOps/NetOps"*. So the
table also asks about patches, certificates, backups, arrays, pools, guests,
clusters, neighbours, firewalls, routing, sensors and who signed in. Three things
about how:

  * a question with more than one program that answers it (Docker or Podman, apt or
    dnf) lists them, and the first one installed is asked;
  * a question no single program answers is a function here (`here=`), whose own
    programs are fixed in the same way, and which only reads;
  * a question that only root can answer is marked (`root=True`). It is asked as
    this account, as ever, unless whoever set the host up let it do more: then the
    setup made `ROOT_MARK` and one sudo rule for this file, and this file runs that
    question, and no other, as root (`main`, `--root`).

A question that names somewhere else (`ping`, `connects`, `certificate`) goes to
one place each time. There is no range and no list of ports here, by
`D-2026-10-25-03`; Pantheon asks its networks first (`src/hosts.py`).
"""
from __future__ import annotations

import json
import os
import platform
import re
import socket
import ssl
import subprocess
import sys
import time
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence, Tuple, Union

TIMEOUT_SECONDS = 20
MAX_OUTPUT_CHARS = 12_000

#: This file as a host has it, and the sign that it may ask as root there. Both
#: are put there by the setup script, the second only when a person ticked it.
SELF = "/usr/local/bin/pantheon-diag"
ROOT_MARK = "/usr/local/lib/pantheon/root-questions"

SYSTEM = platform.system()  # "Linux", "Darwin", "Windows", "FreeBSD", ...

# What an argument may look like, per kind. A unit, a container and a disk
# are names; nothing here takes a path, a flag or a second word.
_UNIT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:-]{0,127}$")
_CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_DISK = re.compile(r"^(sd[a-z]{1,2}|nvme[0-9]{1,2}n[0-9]{1,2}|vd[a-z]{1,2}|hd[a-z]|xvd[a-z]{1,2})$")
_SINCE = re.compile(r"^([1-9][0-9]{0,3})([mhd])$")
_LINES = re.compile(r"^([1-9][0-9]{0,2})$")
_INTERFACE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.@-]{0,31}$")
_PLACE = r"(?:[A-Za-z0-9](?:[A-Za-z0-9._-]{0,251}[A-Za-z0-9])?|[0-9A-Fa-f:]*:[0-9A-Fa-f:.]*)"
_TARGET = re.compile(rf"^{_PLACE}$")
#: `name@address:port` asks one address as one name: a place that serves many.
_PORT_AT = re.compile(rf"^(?:([A-Za-z0-9](?:[A-Za-z0-9._-]{{0,251}}[A-Za-z0-9])?)@)?(?:\[([0-9A-Fa-f:.]+)\]|([A-Za-z0-9](?:[A-Za-z0-9._-]{{0,251}}[A-Za-z0-9])?)):([1-9][0-9]{{0,4}})$")
_WORD = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:@/-]{1,60}$")
#: Folders a disk fills up under. Named, so that no path is ever taken.
FOLDERS = ("root", "var", "home", "srv", "opt", "usr", "tmp")
#: What reads a configuration before it is used, and how each is asked to.
CONFIGS = {
    "nginx": ["nginx", "-t"], "apache": ["apachectl", "configtest"], "haproxy": ["haproxy", "-c", "-f", "/etc/haproxy/haproxy.cfg"],
    "caddy": ["caddy", "validate", "--config", "/etc/caddy/Caddyfile"], "sshd": ["sshd", "-t"], "named": ["named-checkconf", "-z"],
    "unbound": ["unbound-checkconf"], "dnsmasq": ["dnsmasq", "--test"], "kea": ["kea-dhcp4", "-t", "/etc/kea/kea-dhcp4.conf"],
    "keepalived": ["keepalived", "--config-test"], "nftables": ["nft", "-c", "-f", "/etc/nftables.conf"],
    "samba": ["testparm", "-s", "--suppress-prompt"], "postfix": ["postfix", "check"], "chrony": ["chronyd", "-p"],
    "sudo": ["visudo", "-c"], "fstab": ["findmnt", "--verify"], "prometheus": ["promtool", "check", "config", "/etc/prometheus/prometheus.yml"],
}
_DOOR = re.compile(r"^((?:\d{1,3}\.){3}\d{1,3}|\[[0-9a-fA-F:]{2,39}\]):([1-9][0-9]{0,4})$")

ARG_KINDS = {
    "unit": (_UNIT, "a service name, like nginx or nginx.service"),
    "container": (_CONTAINER, "a container's name or id"),
    "disk": (_DISK, "a disk's name under /dev, like sda or nvme0n1"),
    "since": (_SINCE, "a time back, like 30m, 6h or 2d"),
    "lines": (_LINES, "a number of lines from 1 to 999"),
    "interface": (_INTERFACE, "a network interface's name, like eth0"),
    "target": (_TARGET, "one address or name, like 10.0.0.5"),
    "address:port": (_PORT_AT, "one address or name and a port, like 10.0.0.5:443"),
    "word": (_WORD, "one word to look for, like timeout"),
    "folder": (re.compile("^(" + "|".join(FOLDERS) + ")$"), "one of " + ", ".join(FOLDERS)),
    "config": (re.compile("^(" + "|".join(CONFIGS) + ")$"), "one of " + ", ".join(CONFIGS)),
    "door": (_DOOR, "an address and a port, like 192.0.2.10:443"),
}


class Verb(NamedTuple):
    name: str
    says: str                      # one line for the model and the card
    arg: Optional[str]             # a key of ARG_KINDS, or None
    arg_required: bool
    build: Callable[[str, str], Optional[Union[List[str], List[List[str]]]]]   # (system, arg) -> argv, or several to pick from
    area: str = "machine"
    root: bool = False             # only root can answer it in full
    here: Optional[Callable[["Ask", str], Tuple[str, int]]] = None   # a function in this file asks, not one program


#: What a function here asks a program with: `(argv, seconds) -> (what it said, its exit code)`;
#: 127 when it is not installed.
Ask = Callable[..., Tuple[str, int]]


def _since_words(arg: str) -> str:
    m = _SINCE.match(arg or "")
    if not m:
        return "6 hours ago"
    n, unit = m.groups()
    return f"{n} {dict(m='minutes', h='hours', d='days')[unit]} ago"


def _ps(script: str) -> List[str]:
    return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script]


def _uptime(system: str, arg: str):
    if system == "Windows":
        return _ps("(Get-CimInstance Win32_OperatingSystem) | "
                   "Select-Object LastBootUpTime,@{n='Uptime';e={(Get-Date)-$_.LastBootUpTime}} | "
                   "Format-List")
    return ["uptime"]


def _memory(system: str, arg: str):
    if system == "Linux":
        return ["free", "-h"]
    if system == "Darwin":
        return ["vm_stat"]
    if system == "Windows":
        return _ps("Get-CimInstance Win32_OperatingSystem | Select-Object "
                   "TotalVisibleMemorySize,FreePhysicalMemory,TotalVirtualMemorySize,FreeVirtualMemory | "
                   "Format-List")
    return None


def _disk(system: str, arg: str):
    if system == "Linux":
        return ["df", "-hT", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs", "-x", "overlay"]
    if system == "Windows":
        return _ps("Get-Volume | Where-Object DriveLetter | Select-Object DriveLetter,FileSystemLabel,"
                   "FileSystem,HealthStatus,SizeRemaining,Size | Format-Table -AutoSize")
    return ["df", "-h"]


def _inodes(system: str, arg: str):
    if system == "Linux":
        return ["df", "-i", "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs", "-x", "overlay"]
    if system == "Windows":
        return None
    return ["df", "-i"]


def _processes(system: str, arg: str):
    if system == "Linux":
        return ["ps", "-eo", "pid,user,pcpu,pmem,rss,etime,comm", "--sort=-pcpu"]
    if system == "Windows":
        return _ps("Get-Process | Sort-Object CPU -Descending | Select-Object -First 30 "
                   "Id,ProcessName,CPU,WorkingSet64,StartTime | Format-Table -AutoSize")
    return ["ps", "-axo", "pid,user,pcpu,pmem,rss,etime,comm", "-r"]


def _failed(system: str, arg: str):
    if system == "Linux":
        return ["systemctl", "--failed", "--no-pager", "--plain"]
    if system == "Windows":
        return _ps("Get-Service | Where-Object {$_.StartType -eq 'Automatic' -and $_.Status -ne 'Running'} | "
                   "Select-Object Name,DisplayName,Status | Format-Table -AutoSize")
    return None


def _service(system: str, arg: str):
    if system == "Linux":
        return ["systemctl", "status", "--no-pager", "--lines=20", "--", arg]
    if system == "Windows":
        # The name is held to `_UNIT`, which has no quote, so single quotes
        # make it one word for PowerShell too.
        return _ps(f"Get-Service -Name '{arg}' | Select-Object Name,DisplayName,Status,StartType | Format-List")
    if system == "Darwin":
        return ["launchctl", "print", f"system/{arg}"]
    return None


def _journal(system: str, arg: str):
    if system != "Linux":
        return None
    return ["journalctl", "--no-pager", "-o", "short-iso", "-n", "200", "-u", arg]


def _errors(system: str, arg: str):
    if system == "Linux":
        return ["journalctl", "--no-pager", "-o", "short-iso", "-p", "err", "--since",
                _since_words(arg), "-n", "300"]
    if system == "Windows":
        hours = 6
        m = _SINCE.match(arg or "")
        if m:
            n, unit = int(m.group(1)), m.group(2)
            hours = max(1, n // 60) if unit == "m" else (n if unit == "h" else n * 24)
        return _ps("Get-WinEvent -FilterHashtable @{LogName='System','Application';Level=1,2;"
                   f"StartTime=(Get-Date).AddHours(-{hours})}} -MaxEvents 200 -ErrorAction SilentlyContinue | "
                   "Select-Object TimeCreated,ProviderName,Id,Message | Format-Table -Wrap")
    return None


def _kernel(system: str, arg: str):
    if system == "Linux":
        return ["dmesg", "--level=emerg,alert,crit,err,warn", "--ctime", "--nopager"]
    return None


def _listening(system: str, arg: str):
    if system == "Linux":
        return ["ss", "-tuln"]
    if system == "Windows":
        return _ps("Get-NetTCPConnection -State Listen | Select-Object LocalAddress,LocalPort,OwningProcess | "
                   "Sort-Object LocalPort | Format-Table -AutoSize")
    return ["netstat", "-an"]


def _interfaces(system: str, arg: str):
    if system == "Linux":
        return ["ip", "-brief", "address"]
    if system == "Windows":
        return _ps("Get-NetIPAddress | Select-Object InterfaceAlias,AddressFamily,IPAddress,PrefixLength | "
                   "Format-Table -AutoSize")
    return ["ifconfig"]


def _routes(system: str, arg: str):
    if system == "Linux":
        return ["ip", "route"]
    if system == "Windows":
        return _ps("Get-NetRoute | Select-Object DestinationPrefix,NextHop,InterfaceAlias,RouteMetric | "
                   "Format-Table -AutoSize")
    return ["netstat", "-rn"]


def _os(system: str, arg: str):
    if system == "Windows":
        return _ps("Get-CimInstance Win32_OperatingSystem | Select-Object Caption,Version,BuildNumber,"
                   "OSArchitecture | Format-List")
    return ["uname", "-a"]


def _time(system: str, arg: str):
    if system == "Linux":
        return ["timedatectl", "status"]
    if system == "Windows":
        return ["w32tm", "/query", "/status"]
    return ["date"]


def _containers(system: str, arg: str):
    return ["docker", "ps", "--all", "--format", "table {{.Names}}\t{{.Image}}\t{{.Status}}\t{{.RunningFor}}"]


def _container_logs(system: str, arg: str):
    return ["docker", "logs", "--tail", "200", "--timestamps", "--", arg]


def _container(system: str, arg: str):
    return ["docker", "inspect", "--format",
            "{{.Name}} {{.State.Status}} restarts={{.RestartCount}} exit={{.State.ExitCode}} "
            "oom={{.State.OOMKilled}} started={{.State.StartedAt}} health={{if .State.Health}}"
            "{{.State.Health.Status}}{{end}}", "--", arg]


def _zfs(system: str, arg: str):
    if system in ("Linux", "FreeBSD"):
        return ["zpool", "status", "-x"]
    return None


def _smart(system: str, arg: str):
    if system != "Linux":
        return None
    return ["smartctl", "-H", "-A", f"/dev/{arg}"]


def _proxmox(system: str, arg: str):
    if system != "Linux":
        return None
    return ["pvesh", "get", "/cluster/resources", "--output-format", "text"]


#: `B2786`. One connection, closed as it opens: nothing is sent, nothing read.
_TRY = ("import errno, socket, sys\n"
        "try:\n"
        "    socket.create_connection((sys.argv[1], int(sys.argv[2])), 4).close()\n"
        "    print('open')\n"
        "except ConnectionRefusedError:\n"
        "    print('refused')\n"
        "except (TimeoutError, socket.timeout):\n"
        "    print('silent')\n"
        "except (OSError, OverflowError) as e:\n"
        "    print('no route' if getattr(e, 'errno', 0) in (errno.EHOSTUNREACH, errno.ENETUNREACH, errno.EACCES, errno.EPERM) "
        "else 'silent')\n")


def _open(system: str, arg: str):
    at, port = _DOOR.match(arg).groups()
    return [sys.executable, "-I", "-c", _TRY, at.strip("[]"), port]


#: `B2786`. Verbs that open a connection somewhere else: a person's press asks
#: them (`zones.check`), never an agent, for whom one would be a way to look round
#: a network from inside it (`hosts.diagnose`).
PERSONS = ("open",)

VERBS: Dict[str, Verb] = {v.name: v for v in (
    Verb("uptime", "how long the host has been up, and its load", None, False, _uptime),
    Verb("memory", "memory and swap in use", None, False, _memory),
    Verb("disk", "every filesystem's size, use and free space", None, False, _disk),
    Verb("inodes", "inodes in use per filesystem", None, False, _inodes),
    Verb("processes", "processes, busiest first", None, False, _processes),
    Verb("failed", "services that failed or are not running though set to start", None, False, _failed),
    Verb("service", "one service's state and its last lines", "unit", True, _service),
    Verb("journal", "one service's last 200 log lines", "unit", True, _journal),
    Verb("errors", "errors the system logged since a time back (6h unless given)", "since", False, _errors),
    Verb("kernel", "the kernel's warnings and errors", None, False, _kernel),
    Verb("listening", "the ports the host listens on", None, False, _listening),
    Verb("interfaces", "network interfaces and their addresses", None, False, _interfaces),
    Verb("routes", "the routing table", None, False, _routes),
    Verb("os", "the operating system and kernel", None, False, _os),
    Verb("time", "the clock and whether it is synchronised", None, False, _time),
    Verb("containers", "Docker containers and their state", None, False, _containers),
    Verb("container", "one container's state, restarts, exit code and health", "container", True, _container),
    Verb("container_logs", "one container's last 200 log lines", "container", True, _container_logs),
    Verb("zfs", "ZFS pools that are not healthy", None, False, _zfs),
    Verb("smart", "one disk's SMART health and attributes", "disk", True, _smart),
    Verb("open", "whether a connection from here to an address and port gets through", "door", True, _open),
    Verb("proxmox", "a Proxmox cluster's nodes, guests and storage", None, False, _proxmox),
)}


# ── the rest of the job: `B2902` ─────────────────────────────────────────────

def _on(linux=None, *, windows: Optional[str] = None, darwin=None, bsd=None):
    """A question whose program depends only on the system."""
    def build(system: str, arg: str):
        if system == "Linux":
            return linux
        if system == "Windows":
            return _ps(windows) if windows else None
        return darwin if system == "Darwin" else (bsd if system.endswith("BSD") else None)
    return build


def _with(program: Callable[[str], List[str]], *systems: str):
    """A question that takes one word, asked of one program on these systems."""
    def build(system: str, arg: str):
        return program(arg) if system in (systems or ("Linux",)) else None
    return build


def _function(*systems: str):
    """A question a function here answers, on these systems."""
    def build(system: str, arg: str):
        return ["(this table)", arg] if system in (systems or ("Linux",)) else None
    return build


def _docker(*words: str):
    return lambda system, arg: [["docker", *words], ["podman", *words]]


def _place_of(arg: str) -> Tuple[str, int]:
    m = _PORT_AT.match(arg)
    if not m or int(m.group(4)) > 65535:
        raise Refusal(f"“{arg}” is not {ARG_KINDS['address:port'][1]}.")
    return m.group(2) or m.group(3), int(m.group(4))


def _connects(ask: Ask, arg: str) -> Tuple[str, int]:
    host, port = _place_of(arg)
    began = time.monotonic()
    try:
        with socket.create_connection((host, port), timeout=3) as s:
            return f"{arg} connected in {round((time.monotonic() - began) * 1000)} ms, at {s.getpeername()[0]}", 0
    except ConnectionRefusedError:
        return f"{arg} refused the connection: the machine is on, and nothing listens on that port or a firewall rejects it", 1
    except (TimeoutError, socket.timeout):
        return f"{arg} no answer in 3 s: it is off, or a firewall drops it", 1
    except OSError as e:
        return f"{arg} could not be reached: {e.strerror or type(e).__name__}", 1


def _served(ask: Ask, host: str, port: int, name: str, seconds: float) -> Optional[str]:
    """The certificate served at one place, in one line; None when it speaks no TLS."""
    context = ssl.create_default_context()
    context.check_hostname, context.verify_mode = False, ssl.CERT_NONE      # an expired one is what is looked for
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        with socket.create_connection((host, port), timeout=seconds) as raw:
            raw.settimeout(seconds)
            with context.wrap_socket(raw, server_hostname=name or None) as s:
                der, version = s.getpeercert(binary_form=True) or b"", s.version()
    except (OSError, ValueError):
        return None
    said, code = ask(["openssl", "x509", "-inform", "PEM", "-noout", "-subject", "-issuer", "-enddate", "-ext", "subjectAltName"],
                     sent=ssl.DER_cert_to_PEM_cert(der))
    if code:
        return f"{port} serves a certificate ({version}), and openssl is not here to read it"
    field = lambda word: (re.search(rf"^{word}\s*=\s*(.*)$", said, re.M) or [None, ""])[1].strip()  # noqa: E731
    names = ", ".join(re.findall(r"(?:DNS|IP Address):([^,\s]+)", said))
    until, left = field("notAfter"), ""
    try:
        days = int((ssl.cert_time_to_seconds(until) - time.time()) // 86400)
        left = f" (in {days} days)" if days >= 0 else f" (EXPIRED {-days} days ago)"
    except ValueError:  # no readable date is an answer without the days left
        pass
    return f"{port} {field('subject')} for {names or 'no name'}; issuer {field('issuer')}; expires {until}{left}; {version}"


def _certificate(ask: Ask, arg: str) -> Tuple[str, int]:
    host, port = _place_of(arg)
    name = arg.rpartition("@")[0] or ("" if re.fullmatch(r"[0-9.]+|.*:.*", host) else host)
    said = _served(ask, host, port, name, 5)
    return (said, 0) if said else (f"{arg} serves no certificate over TLS 1.2 or newer, or did not answer", 1)


def _certificates(ask: Ask, arg: str) -> Tuple[str, int]:
    """Every port this machine itself listens on, asked once for its certificate."""
    said, code = ask(["ss", "-Htln"])
    if code:
        return said, code
    ports = sorted({int(m) for m in re.findall(r"\S+:(\d+)\s+\S+:\*", said)} - {22, 25, 53, 111})
    found, ends = [], time.monotonic() + 14
    for port in ports[:60]:
        if time.monotonic() > ends:
            found.append("(stopped here: the rest was not asked in time)")
            break
        line = _served(ask, "127.0.0.1", port, "", 1)
        if line:
            found.append(line)
    return "\n".join(found) or "nothing on this machine listens with a certificate", 0


def _updates(ask: Ask, arg: str) -> Tuple[str, int]:
    """Which updates wait, by whichever package manager is here, and whether a
    restart is due. Each only works out what it would do."""
    lines: List[str] = []
    for argv, line, fine in (
            (["apt-get", "-s", "-q", "-o", "Debug::NoLocking=true", "dist-upgrade"], r"^Inst (\S+) (?:\[(\S+)\] )?\((\S+) ([^)]*)\)", (0,)),
            (["dnf", "-q", "-C", "check-update"], r"^(\S+\.(?:x86_64|aarch64|noarch|i686))\s+(\S+)\s+(\S+)", (0, 100)),
            (["zypper", "-n", "--no-refresh", "list-updates"], r"^v\s*\|\s*([^|]+)\|\s*([^|]+)\|\s*([^|]+)\|\s*([^|]+)", (0,)),
            (["pacman", "-Qu"], r"^(\S+) (\S+) -> (\S+)", (0, 1)),
            (["apk", "version", "-l", "<"], r"^(\S+)\s+<\s+(\S+)", (0,)),
            (["pkg", "version", "-vL="], r"^(\S+)\s+<\s+(.*)", (0,)),
            (["softwareupdate", "-l", "--no-scan"], r"^\s*\* Label: (.*)", (0,))):
        said, code = ask(argv)
        if code == 127:
            continue
        if code not in fine:
            return said, code
        rows = re.findall(line, said, re.M)
        rows = [r if isinstance(r, tuple) else (r,) for r in rows]
        lines.append(f"{len(rows)} update{'' if len(rows) == 1 else 's'} waiting, says {argv[0]} from what it last fetched:")
        lines += ["  " + " ".join(p.strip() for p in r if p.strip()) + (" (security)" if "ecurity" in " ".join(r) else "") for r in rows[:200]]
        break
    else:
        return "no package manager this table knows is here", 127
    held, code = ask(["apt-mark", "showhold"])
    if not code and held.strip():
        lines.append("Held back: " + ", ".join(held.split()))
    needs, code = _read("/var/run/reboot-required"), 1
    if needs is None:
        said, code = ask(["needs-restarting", "-r"])
    if needs is not None or code == 1 and "eboot" in said:
        lines.append("A restart is needed" + (": " + ", ".join(sorted(set((_read("/var/run/reboot-required.pkgs") or "").split()))) if needs else "") + ".")
    else:
        lines.append("No restart is asked for.")
    return "\n".join(lines), 0


def _read(path: str, most: int = 200_000) -> Optional[str]:
    """A file named in this table, or None when it is not there to read."""
    try:
        with open(path, encoding="utf-8", errors="replace") as fh:
            return fh.read(most)
    except OSError:
        return None


_BACKUP_WORDS = ("backup", "restic", "borg", "kopia", "duplicati", "duplicity", "rsnapshot", "sanoid", "syncoid", "zfs-auto-snapshot", "pgbackrest",
                 "barman", "wal-g", "velero", "veeam", "bacula", "bareos", "proxmox-backup", "snapper", "timeshift", "rclone")


def _backups(ask: Ask, arg: str) -> Tuple[str, int]:
    """What backed up here and how it ended: Proxmox's own runs, and the last run
    of every unit and timer named like a backup. What it can't see, it says."""
    lines: List[str] = []
    said, code = ask(["pvesh", "get", "/nodes/localhost/tasks", "--typefilter", "vzdump", "--limit", "40", "--output-format", "json"])
    if not code:
        try:
            for t in json.loads(said):
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(int(t.get("starttime") or 0)))
                ended = t.get("status") or "still running"
                lines.append(f"{when} vzdump {t.get('id') or 'several guests'} {'OK' if ended == 'OK' else 'FAILED: ' + str(ended)}")
            lines = lines or ["Proxmox has run no backup it still knows of."]
        except (ValueError, TypeError, AttributeError):
            lines.append("Proxmox's own list of backups could not be read.")
    elif code != 127:
        lines.append("Proxmox is here, and its backup runs could not be read: " + said.strip()[:200])
    said, code = ask(["systemctl", "list-units", "--all", "--plain", "--no-legend", "--no-pager", "--type=service,timer"])
    units = [w for w in (row.split()[0] for row in said.splitlines() if row.split()) if any(b in w.lower() for b in _BACKUP_WORDS)] if not code else []
    for unit in units[:20]:
        if unit.endswith(".timer"):
            show, _ = ask(["systemctl", "show", unit, "-p", "LastTriggerUSec,NextElapseUSecRealtime"])
        else:
            show, _ = ask(["systemctl", "show", unit, "-p", "Result,ExecMainStatus,ExecMainExitTimestamp,ActiveState"])
        lines.append(f"{unit}: " + ", ".join(p for p in show.split("\n") if p and not p.endswith("=")))
    if not lines:
        return "no backup runs are known on this machine: no Proxmox, and no unit named like a backup. One started another way (a cron job, a script) does not show here", 0
    return "\n".join(lines), 0


#: Where LXD answers, once it is there. Ubuntu ships an `lxc` that installs LXD when
#: root runs it, so the program alone is no sign of it, and is not started to see.
LXD_AT = ("/var/snap/lxd/common/lxd/unix.socket", "/var/lib/lxd/unix.socket")


def _guests(ask: Ask, arg: str) -> Tuple[str, int]:
    """Virtual machines and system containers, whatever runs them."""
    out = []
    for title, argv in (("Proxmox virtual machines", ["qm", "list"]), ("Proxmox containers", ["pct", "list"]),
                        ("libvirt", ["virsh", "list", "--all"]), ("Incus", ["incus", "list", "--format", "compact"]),
                        ("LXD", ["lxc", "list", "--format", "compact"]), ("Xen", ["xe", "vm-list", "params=name-label,power-state,memory-static-max"]),
                        ("bhyve", ["vm", "list"]), ("jails", ["jls"])):
        if argv[0] == "lxc" and not any(os.path.exists(at) for at in LXD_AT):
            continue
        said, code = ask(argv)
        if code != 127:
            out.append(f"{title}:\n{said.rstrip() or '(none)'}")
    return ("\n\n".join(out), 0) if out else ("nothing that runs virtual machines or system containers is here", 127)


def _each(*asks: Tuple[str, List[str]], none: str):
    """Every one of these that is installed, under its name."""
    def answer(ask: Ask, arg: str) -> Tuple[str, int]:
        out, worst = [], 0
        for title, argv in asks:
            said, code = ask(argv)
            if code != 127:
                out.append(f"{title}:\n{said.rstrip() or '(nothing)'}")
                worst = worst or code
        return ("\n\n".join(out), worst) if out else (none, 127)
    return answer


def _files(*paths: Tuple[str, str], none: str):
    """What each of these files says, under its name."""
    def answer(ask: Ask, arg: str) -> Tuple[str, int]:
        out = [f"{title}:\n{text.rstrip()}" for title, text in ((t, _read(p, 8000)) for t, p in paths) if text is not None]
        return ("\n\n".join(out), 0) if out else (none, 1)
    return answer


def _leases(ask: Ask, arg: str) -> Tuple[str, int]:
    """Addresses this machine has handed out: dnsmasq, ISC and Kea."""
    rows, seen = [], False
    for path in ("/var/lib/misc/dnsmasq.leases", "/var/lib/dnsmasq/dnsmasq.leases", "/etc/pihole/dhcp.leases"):
        for line in (_read(path) or "").splitlines():
            p = line.split()
            if len(p) >= 4 and p[0].isdigit():
                rows.append((p[2], p[1], p[3].replace("*", ""), "" if p[0] == "0" else time.strftime("%Y-%m-%d %H:%M", time.localtime(int(p[0])))))
        seen = seen or _read(path, 1) is not None
    text = _read("/var/lib/dhcp/dhcpd.leases") or _read("/var/lib/dhcpd/dhcpd.leases")
    seen = seen or text is not None
    for ip, body in re.findall(r"^lease (\S+) \{(.*?)^\}", text or "", re.M | re.S):
        if "binding state active" in body:
            pick = lambda p: (re.search(p, body) or [None, ""])[1]  # noqa: E731,B023 — used before the loop goes on
            rows.append((ip, pick(r"hardware ethernet ([^;]+);"), pick(r'client-hostname "([^"]*)"'), pick(r"ends \d (\S+ \S+);")))
    text = _read("/var/lib/kea/kea-leases4.csv")
    seen = seen or text is not None
    for line in (text or "").splitlines()[1:]:
        p = line.split(",")
        if len(p) >= 10 and p[9] == "0" and p[4].isdigit() and int(p[4]) > time.time():
            rows.append((p[0], p[1], p[8], time.strftime("%Y-%m-%d %H:%M", time.localtime(int(p[4])))))
    if not seen:
        return "no lease file of dnsmasq, ISC dhcpd or Kea can be read here", 1
    last = {r[0]: r for r in rows}      # ISC and Kea append: the last line for an address is what stands
    return "\n".join(f"{ip} {mac} {name or '(no name)'} until {until or 'no end'}" for ip, mac, name, until in last.values()) or "no address is leased now", 0


def _memory_errors(ask: Ask, arg: str) -> Tuple[str, int]:
    base, out = "/sys/devices/system/edac/mc", []
    try:
        for mc in sorted(d for d in os.listdir(base) if re.fullmatch(r"mc\d+", d)):
            put_right, not_right = (_read(f"{base}/{mc}/{f}") or "?" for f in ("ce_count", "ue_count"))
            out.append(f"{mc}: {put_right.strip()} errors put right, {not_right.strip()} not")
            for dimm in sorted(d for d in os.listdir(f"{base}/{mc}") if re.fullmatch(r"(dimm|rank)\d+", d)):
                bad = [(_read(f"{base}/{mc}/{dimm}/{f}") or "0").strip() for f in ("dimm_ce_count", "dimm_ue_count")]
                if bad != ["0", "0"]:
                    out.append(f"  {(_read(f'{base}/{mc}/{dimm}/dimm_label') or dimm).strip()}: {bad[0]} put right, {bad[1]} not")
    except OSError:  # no such folder is a machine that counts none, said below
        pass
    return ("\n".join(out), 0) if out else ("the kernel counts no memory errors here: no ECC memory, or no driver for it", 0)


def _ups(ask: Ask, arg: str) -> Tuple[str, int]:
    said, code = ask(["apcaccess", "status"])
    if code != 127:
        return said, code
    names, code = ask(["upsc", "-l"])
    if code == 127:
        return "neither apcupsd nor NUT is here to ask a UPS", 127
    return "\n\n".join(f"{n}:\n{ask(['upsc', n])[0].rstrip()}" for n in names.split()[:8] if _UNIT.match(n)) or "NUT knows no UPS here", 0


def _biggest(ask: Ask, arg: str) -> Tuple[str, int]:
    """What fills one of the named folders, biggest first, on its own disk."""
    said, code = ask(["du", "-x", "-m", "-d", "3", "-t", "50M", "/" if arg == "root" else f"/{arg}"], seconds=18)
    rows = sorted((r for r in (line.split("\t", 1) for line in said.splitlines()) if len(r) == 2 and r[0].isdigit()), key=lambda r: -int(r[0]))
    if not rows:
        return said, code
    text = "\n".join(f"{int(mb):>8} MB  {path}" for mb, path in rows[:40])
    if code:
        text += "\n(some folders could not be read as this account, so this is not all of it)"
    return text, 0


def _health(ask: Ask, arg: str) -> Tuple[str, int]:
    """`B2918`. *Is this machine all right?* asked once: every part of it looked at, and
    only what is not right told whole. What it did not look at, it says."""
    bad: List[str] = []
    fine: List[str] = []

    def part(name: str, wrong: Sequence[str]) -> None:
        bad.extend(wrong) if wrong else fine.append(name)
    said, code = ask(["systemctl", "--failed", "--no-legend", "--no-pager", "--plain"])
    if not code:
        part("services", [f"failed: {ln.split()[0]} (ask `service` about it)" for ln in said.splitlines() if re.match(r"\S+\.\w+\s", ln)][:20])
    for flag, what in (("-P", "full"), ("-iP", "out of inodes")):
        said, code = ask(["df", flag, "-x", "tmpfs", "-x", "devtmpfs", "-x", "squashfs", "-x", "overlay", "-x", "efivarfs", "-x", "iso9660"])
        rows = [ln.split(None, 5) for ln in said.splitlines()[1:]]
        full = [f"{r[5]} is {r[4]} {what}" for r in rows if len(r) == 6 and r[4].rstrip("%").isdigit() and int(r[4][:-1]) >= 90]
        if rows:
            part("room on disk" if what == "full" else "inodes", full)
    said, code = ask(["zpool", "status", "-x"])
    if "all pools" in said or "state:" in said:
        ok = "all pools are healthy" in said
        part("ZFS pools", [] if ok else ["a ZFS pool is not healthy: " + "; ".join(
            ln.strip() for ln in said.splitlines() if re.match(r"\s*(?:pool|state|status):", ln))[:400] + " (ask `pools`)"])
    arrays = _read("/proc/mdstat") or ""
    if re.search(r"^md\S* :", arrays, re.M):
        part("software RAID", [f"{m.group(1)} runs with a disk missing: [{m.group(2)}] (ask `raid`)"
                               for m in re.finditer(r"^(md\S*) :.*\n(?:.*\n)??.*\[([U_]*_[U_]*)\]", arrays, re.M)])
    mounts = [ln.split() for ln in (_read("/proc/mounts") or "").splitlines()]
    part("mounts", [f"{m[1]} went read-only" for m in mounts if len(m) > 3 and m[2] in ("ext4", "xfs", "btrfs", "ext3") and "ro" in m[3].split(",")
                    and "errors=remount-ro" in m[3]])
    has = {k: int(v) for k, v in re.findall(r"^(\w+):\s+(\d+)", _read("/proc/meminfo") or "", re.M)}
    if has.get("MemTotal"):
        left = 100 * has.get("MemAvailable", 0) // has["MemTotal"]
        part("memory", [f"only {left}% of the memory is free to use"] if left < 5 else [])
    said, code = ask(["journalctl", "-k", "--no-pager", "-o", "short-iso", "--since", "24 hours ago", "-n", "5", "--grep=Out of memory|I/O error|Machine check"])
    if code in (0, 1):
        part("the kernel's log", [f"the kernel said: {ln[:200]}" for ln in said.splitlines() if ln.strip() and not ln.startswith("--")])
    counts = re.findall(r": \d+ errors put right, (\d+) not", _memory_errors(ask, "")[0])
    if counts:
        part("memory errors", ["memory errors that could not be put right (ask `memory_errors`)"] if any(int(c) for c in counts) else [])
    busy, cores = (_read("/proc/loadavg") or "").split(), os.cpu_count() or 1
    if len(busy) > 2:
        part("load", [f"the load is {busy[1]} on {cores} processors"] if float(busy[1]) > 2 * cores else [])
    said, code = ask(["timedatectl", "show", "-p", "NTPSynchronized", "--value"])
    if not code and said.strip():
        part("the clock", [] if said.strip() == "yes" else ["the clock follows no other clock (ask `time`)"])
    said, code = _backups(ask, "")
    if not code and not said.startswith("no backup runs"):
        part("backups that ran here", [f"a backup failed: {ln[:200]}" for ln in said.splitlines() if "FAILED" in ln][:3])
    if _read("/var/run/reboot-required") is not None:
        bad.append("a restart is due for an update to take hold (ask `updates`)")
    out = ["Not right here:", *(f"- {b}" for b in bad)] if bad else ["Nothing is wrong in what was looked at."]
    if fine:
        out.append("Looked at and fine: " + ", ".join(fine) + ".")
    if said.startswith("no backup runs"):
        out.append("No backup is known to run on this machine itself.")
    out.append("Not looked at: a disk's own health (`smart`), certificates (`certificates`), updates (`updates`).")
    return "\n".join(out), 0


def _dmi(ask: Ask, arg: str) -> Tuple[str, int]:
    said, code = ask(["dmidecode", "-q", "-t", "system", "-t", "bios", "-t", "baseboard", "-t", "processor", "-t", "memory"])
    if not code:
        return said, code
    base, words = "/sys/class/dmi/id", (("Maker", "sys_vendor"), ("Model", "product_name"), ("BIOS", "bios_version"), ("BIOS date", "bios_date"))
    rows = [f"{w}: {(_read(f'{base}/{f}') or '').strip()}" for w, f in words if _read(f"{base}/{f}")]
    return ("\n".join(rows + ["(only root can read the memory slots and serial numbers)"]), 0) if rows else (said, code)


_REST: Tuple[Verb, ...] = (
    # the machine
    Verb("health", "whether this machine is all right: all of it looked at, and only what is wrong told", None, False, _function(), root=True, here=_health),
    Verb("load", "what the processor, memory and disks do over three seconds", None, False, _on(["vmstat", "-w", "1", "3"], darwin=["vm_stat"], bsd=["vmstat", "-c", "3", "-w", "1"])),
    Verb("pressure", "how long work waited for processor, memory and disk", None, False, _function(), here=_files(
        ("processor", "/proc/pressure/cpu"), ("memory", "/proc/pressure/memory"), ("disk", "/proc/pressure/io"), none="this kernel does not measure pressure")),
    Verb("boots", "when the machine started, and each time before", None, False, _on(["journalctl", "--list-boots", "--no-pager"], windows=(
        "Get-WinEvent -FilterHashtable @{LogName='System';Id=1074,6005,6006,6008,41} -MaxEvents 40 | Select-Object TimeCreated,Id,Message | Format-Table -Wrap"),
        darwin=["last", "reboot"], bsd=["last", "reboot"])),
    Verb("timers", "what runs on a schedule, when it last ran and when it runs next", None, False, _on(["systemctl", "list-timers", "--all", "--no-pager"], windows=(
        "Get-ScheduledTask | Where-Object State -ne 'Disabled' | Get-ScheduledTaskInfo | Select-Object TaskName,LastRunTime,LastTaskResult,NextRunTime | Format-Table -AutoSize"))),
    Verb("log_search", "the log lines since yesterday that hold a word", "word", True, _with(lambda a: [
        "journalctl", "--no-pager", "-o", "short-iso", "--since", "24 hours ago", "-n", "200", "--case-sensitive=no", f"--grep={re.escape(a)}"])),
    Verb("updates", "which updates wait, and whether a restart is due", None, False, _function("Linux", "FreeBSD", "Darwin"), area="upkeep", here=_updates),
    Verb("certificates", "every certificate this machine serves, and when each runs out", None, False, _function(), area="upkeep", here=_certificates),
    Verb("backups", "the backups that ran here, and how they ended", None, False, _function(), area="upkeep", root=True, here=_backups),
    Verb("config", "whether a service's configuration would load, asked before it is used", "config", True, _with(lambda a: CONFIGS[a]), area="upkeep", root=True),
    Verb("sign_ins", "who signed in, and from where", None, False, _on(["last", "-n", "60", "-w"], darwin=["last", "-60"], bsd=["last", "-n", "60", "-w"]), area="upkeep"),
    Verb("failed_sign_ins", "sign-ins that failed", None, False, _on(["lastb", "-n", "100", "-w"], windows=(
        "Get-WinEvent -FilterHashtable @{LogName='Security';Id=4625} -MaxEvents 60 | Select-Object TimeCreated,Message | Format-Table -Wrap")), area="upkeep", root=True),
    Verb("time_sources", "which clocks it follows, and how far off each is", None, False, lambda s, a: [["chronyc", "-n", "sources", "-v"], ["ntpq", "-pn"], [
        "timedatectl", "timesync-status", "--no-pager"]] if s == "Linux" else (["w32tm", "/query", "/peers"] if s == "Windows" else None), area="upkeep"),
    # the network
    Verb("neighbours", "the machines it has spoken to on its own networks: address and hardware address", None, False, _on(
        ["ip", "neighbour"], windows="Get-NetNeighbor | Where-Object State -ne 'Unreachable' | Select-Object ifIndex,IPAddress,LinkLayerAddress,State | Format-Table -AutoSize",
        darwin=["arp", "-an"], bsd=["arp", "-an"]), area="network"),
    Verb("lldp", "which switch and port each of its cables goes to", None, False, _on([["lldpctl"], ["lldpcli", "show", "neighbors"], ["networkctl", "lldp", "--no-pager"]]), area="network", root=True),
    Verb("links", "every interface's traffic, errors and drops", None, False, _on(["ip", "-s", "-s", "link"], windows=(
        "Get-NetAdapterStatistics | Format-List Name,ReceivedBytes,ReceivedPacketErrors,ReceivedDiscardedPackets,SentBytes,OutboundPacketErrors,OutboundDiscardedPackets"),
        darwin=["netstat", "-ib"], bsd=["netstat", "-ib"]), area="network"),
    Verb("nic", "one interface's speed, duplex and whether it has a cable", "interface", True, _with(lambda a: ["ethtool", a]), area="network"),
    Verb("nic_errors", "one interface's own error counters", "interface", True, _with(lambda a: ["ethtool", "-S", a]), area="network", root=True),
    Verb("bond", "one bond: which of its links carry traffic", "interface", True, _with(lambda a: ["cat", f"/proc/net/bonding/{a}"]), area="network"),
    Verb("vlans", "which VLANs each bridge port carries", None, False, _on(["bridge", "vlan", "show"]), area="network"),
    Verb("connections", "the connections open now", None, False, _on(["ss", "-tun"], windows=(
        "Get-NetTCPConnection -State Established | Select-Object LocalAddress,LocalPort,RemoteAddress,RemotePort | Format-Table -AutoSize"),
        darwin=["netstat", "-an", "-p", "tcp"], bsd=["netstat", "-an", "-p", "tcp"]), area="network"),
    Verb("firewall", "the firewall rules in force on this machine", None, False, lambda s, a: [["nft", "list", "ruleset"], ["iptables-save"]] if s == "Linux" else (
        _ps("Get-NetFirewallRule -Enabled True -Direction Inbound | Select-Object -First 200 DisplayName,Action,Profile | Format-Table -AutoSize") if s == "Windows"
        else ["pfctl", "-sr"]), area="network", root=True),
    Verb("resolvers", "which DNS servers it asks", None, False, lambda s, a: [["resolvectl", "status", "--no-pager"], ["cat", "/etc/resolv.conf"]] if s == "Linux" else (
        _ps("Get-DnsClientServerAddress | Format-Table -AutoSize") if s == "Windows" else ["cat", "/etc/resolv.conf"]), area="network"),
    Verb("lookup", "what one name resolves to, asked the way this machine asks", "target", True, lambda s, a: _ps(
        f"Resolve-DnsName -Name '{a}' | Format-Table -AutoSize") if s == "Windows" else (["getent", "ahosts", a] if s != "Darwin" else ["dscacheutil", "-q", "host", "-a", "name", a]), area="network"),
    Verb("ping", "whether one address answers, from this machine", "target", True, lambda s, a: ["ping", "-n", "3", "-w", "2000", a] if s == "Windows"
         else ["ping", "-n", "-c", "3", "-W", "2", a], area="network"),
    Verb("trace", "the way from this machine to one address", "target", True, lambda s, a: ["tracert", "-d", "-h", "15", "-w", "1000", a] if s == "Windows"
         else [["tracepath", "-n", "-m", "15", a], ["traceroute", "-n", "-q", "1", "-w", "1", "-m", "15", a]], area="network"),
    Verb("connects", "whether this machine can connect to one address and port", "address:port", True, _function("Linux", "Darwin", "FreeBSD", "Windows"), area="network", here=_connects),
    Verb("certificate", "the certificate one address and port serves, seen from this machine", "address:port", True, _function("Linux", "Darwin", "FreeBSD"), area="network", here=_certificate),
    Verb("leases", "the addresses this machine's DHCP server handed out", None, False, _function(), area="network", root=True, here=_leases),
    Verb("bgp", "BGP neighbours, on a machine that routes", None, False, _on([["vtysh", "-c", "show bgp summary"], ["birdc", "-r", "show", "protocols"]]), area="network", root=True),
    Verb("ospf", "OSPF neighbours, on a machine that routes", None, False, _on([["vtysh", "-c", "show ip ospf neighbor"], ["birdc", "-r", "show", "ospf", "neighbors"]]), area="network", root=True),
    Verb("vpn", "WireGuard and Tailscale peers, and when each was last heard", None, False, _function("Linux", "FreeBSD", "Darwin"), area="network", root=True, here=_each(
        ("WireGuard", ["wg", "show"]), ("Tailscale", ["tailscale", "status"]), ("IPsec", ["swanctl", "--list-sas"]), none="no WireGuard, Tailscale or strongSwan is here")),
    # storage
    Verb("disks", "the disks, what is on them and where it is mounted", None, False, _on(["lsblk", "-o", "NAME,SIZE,TYPE,FSTYPE,MOUNTPOINT,MODEL,SERIAL,STATE"], windows=(
        "Get-PhysicalDisk | Select-Object FriendlyName,SerialNumber,MediaType,HealthStatus,OperationalStatus,Size | Format-Table -AutoSize"),
        darwin=["diskutil", "list"], bsd=["geom", "disk", "list"]), area="storage"),
    Verb("biggest", "what fills a folder, biggest first", "folder", True, _function("Linux", "FreeBSD", "Darwin"), area="storage", root=True, here=_biggest),
    Verb("io", "how busy each disk is and how long it takes to answer", None, False, _on(["iostat", "-xz", "1", "2"]), area="storage"),
    Verb("mounts", "what is mounted where, and how", None, False, _on(["findmnt", "--real", "-o", "TARGET,SOURCE,FSTYPE,OPTIONS"], darwin=["mount"], bsd=["mount"]), area="storage"),
    Verb("pools", "every ZFS pool: size, health, each disk in it and its last scrub", None, False, lambda s, a: ["zpool", "status", "-v"] if s in ("Linux", "FreeBSD") else None, area="storage"),
    Verb("datasets", "every ZFS dataset's use, what is free and its quota", None, False, lambda s, a: ["zfs", "list", "-o", "name,used,avail,refer,quota,mountpoint"] if s in (
        "Linux", "FreeBSD") else None, area="storage"),
    Verb("snapshots", "ZFS snapshots, newest first", None, False, lambda s, a: ["zfs", "list", "-t", "snapshot", "-o", "name,used,creation", "-S", "creation"] if s in (
        "Linux", "FreeBSD") else None, area="storage"),
    Verb("raid", "software RAID arrays, and one that is rebuilding", None, False, _on(["cat", "/proc/mdstat"]), area="storage"),
    Verb("volumes", "LVM volumes and the free space around them", None, False, _function(), area="storage", root=True, here=_each(
        ("Groups", ["vgs"]), ("Volumes", ["lvs", "-a", "-o", "+devices"]), none="LVM is not here")),
    Verb("paths", "multipath and iSCSI: every path to shared storage", None, False, _function(), area="storage", root=True, here=_each(
        ("Multipath", ["multipath", "-ll"]), ("iSCSI", ["iscsiadm", "-m", "session"]), none="no multipath or iSCSI is here")),
    Verb("exports", "folders shared over NFS and SMB, and with whom", None, False, _function("Linux", "FreeBSD"), area="storage", root=True, here=_each(
        ("NFS", ["exportfs", "-v"]), ("SMB", ["testparm", "-s", "--suppress-prompt"]), none="nothing here shares folders over NFS or SMB")),
    Verb("ceph", "a Ceph cluster's health and use", None, False, _function(), area="storage", root=True, here=_each(
        ("Health", ["ceph", "health", "detail"]), ("Status", ["ceph", "status"]), ("Disks", ["ceph", "osd", "tree"]), none="Ceph is not here")),
    # hardware
    Verb("sensors", "temperatures, fans and voltages", None, False, _on(["sensors"]), area="hardware"),
    Verb("hardware", "the maker, model, firmware, processors and memory slots", None, False, lambda s, a: ["(this table)", a] if s in ("Linux", "FreeBSD") else (_ps(
        "Get-CimInstance Win32_ComputerSystem | Format-List Manufacturer,Model,TotalPhysicalMemory; Get-CimInstance Win32_BIOS | Format-List SMBIOSBIOSVersion,ReleaseDate,SerialNumber")
        if s == "Windows" else ["system_profiler", "SPHardwareDataType"]), area="hardware", root=True, here=_dmi),
    Verb("memory_errors", "memory errors the hardware counted, by module", None, False, _function(), area="hardware", here=_memory_errors),
    Verb("gpu", "graphics cards: use, memory, temperature", None, False, lambda s, a: [["nvidia-smi"], ["rocm-smi"], ["amd-smi", "monitor"]] if s in ("Linux", "Windows") else None, area="hardware"),
    Verb("ups", "the UPS: on mains or battery, how full and how long it lasts", None, False, _function("Linux", "FreeBSD", "Darwin"), area="hardware", here=_ups),
    # what runs on it
    Verb("guests", "virtual machines and system containers, and which run", None, False, lambda s, a: _ps(
        "Get-VM | Select-Object Name,State,CPUUsage,MemoryAssigned,Uptime,ReplicationHealth | Format-Table -AutoSize") if s == "Windows" else (
        ["(this table)", a] if s in ("Linux", "FreeBSD") else None), area="guests", root=True, here=_guests),
    Verb("cluster", "a cluster's quorum and members", None, False, _function(), area="guests", root=True, here=_each(
        ("Proxmox", ["pvecm", "status"]), ("High availability", ["ha-manager", "status"]), ("Replication", ["pvesr", "status"]), ("Pacemaker", ["crm_mon", "-1"]),
        none="no Proxmox or Pacemaker cluster is here")),
    Verb("container_use", "processor and memory each container uses", None, False, _docker("stats", "--no-stream"), area="guests", root=True),
    Verb("container_space", "disk space images, containers and volumes take", None, False, _docker("system", "df"), area="guests", root=True),
    Verb("compose", "Compose projects and whether they run", None, False, _docker("compose", "ls", "--all"), area="guests", root=True),
    Verb("nodes", "a Kubernetes cluster's nodes", None, False, lambda s, a: _kube("get", "nodes", "-o", "wide"), area="guests", root=True),
    Verb("pods", "every Kubernetes pod, where it runs and its restarts", None, False, lambda s, a: _kube("get", "pods", "-A", "-o", "wide"), area="guests", root=True),
    Verb("cluster_events", "what a Kubernetes cluster warned about lately", None, False, lambda s, a: _kube(
        "get", "events", "-A", "--field-selector", "type=Warning", "--sort-by=.lastTimestamp"), area="guests", root=True),
    Verb("mail_queue", "mail waiting to leave this machine", None, False, _on(["postqueue", "-p"], bsd=["postqueue", "-p"]), area="upkeep"),
)


def _kube(*words: str) -> List[List[str]]:
    return [["kubectl", *words], ["k3s", "kubectl", *words], ["microk8s", "kubectl", *words]]


VERBS.update({v.name: v for v in _REST})
#: Read in part by any account, in full by root; or not at all.
_ROOT_TOO = ("containers", "container", "container_logs", "smart", "proxmox", "kernel", "journal", "errors", "service")
VERBS.update({n: VERBS[n]._replace(root=True) for n in _ROOT_TOO})
for _name, _area in (("disk", "storage"), ("inodes", "storage"), ("zfs", "storage"), ("smart", "storage"), ("listening", "network"), ("interfaces", "network"),
                     ("routes", "network"), ("time", "upkeep"), ("containers", "guests"), ("container", "guests"), ("container_logs", "guests"), ("proxmox", "guests")):
    VERBS[_name] = VERBS[_name]._replace(area=_area)
AREAS = {"machine": "The machine", "upkeep": "Upkeep", "network": "Network", "storage": "Storage", "hardware": "Hardware", "guests": "What runs on it"}

#: Words people and models use for a question by another name.
ALSO = {"cpu": "load", "ram": "memory", "storage": "disk", "space": "disk", "filesystems": "disk", "ports": "listening", "docker": "containers",
        "arp": "neighbours", "neighbors": "neighbours", "neighbor": "neighbours", "ntp": "time", "clock": "time", "patches": "updates", "packages": "updates",
        "reboot": "updates", "reboot_required": "updates", "certs": "certificates", "ssl": "certificates", "tls": "certificates", "cert": "certificate", "backup": "backups",
        "vms": "guests", "nfs": "exports", "smb": "exports", "shares": "exports", "dns": "resolvers", "resolve": "lookup", "dig": "lookup",
        "nslookup": "lookup", "traceroute": "trace", "port": "connects", "connect": "connects", "reach": "connects", "telnet": "connects", "nc": "connects", "zpool": "pools", "pool": "pools",
        "mdadm": "raid", "lvm": "volumes", "iptables": "firewall", "nft": "firewall", "nftables": "firewall", "temperature": "sensors", "temperatures": "sensors", "fans": "sensors",
        "dmidecode": "hardware", "bios": "hardware", "ecc": "memory_errors", "logs": "journal", "log": "journal", "status": "service", "dmesg": "kernel", "logins": "sign_ins",
        "last": "sign_ins", "cron": "timers", "schedule": "timers", "schedules": "timers", "wireguard": "vpn", "tailscale": "vpn", "du": "biggest", "iostat": "io", "lsblk": "disks", "df": "disk",
        "free": "memory", "top": "processes", "ps": "processes", "ss": "listening", "netstat": "connections", "ethtool": "nic", "nvidia": "gpu", "nvidia-smi": "gpu", "dhcp": "leases",
        "configtest": "config", "validate": "config", "interface": "interfaces", "route": "routes", "healthy": "health", "ok": "health", "overview": "health", "summary": "health", "services": "failed"}


class Refusal(Exception):
    """A sentence: why this question was not asked."""


def named(verb: str) -> str:
    """The question's own name, for another word people use for it."""
    name = str(verb or "").strip().lower().replace("-", "_").replace(" ", "_")
    return name if name in VERBS else ALSO.get(name, name)


def question(verb: str, arg: str = "") -> Tuple[str, str]:
    """One question by its own name, and its argument, each held to this table,
    or `Refusal`. Whatever machine it is for: Pantheon asks here before anything
    is sent, and the machine asks again. Pure."""
    name = named(verb)
    v = VERBS.get(name)
    if v is None:
        raise Refusal(f"“{verb}” is not a diagnose verb. The verbs are {', '.join(VERBS)}.")
    arg = str(arg or "").strip()
    if v.arg is None:
        if arg:
            raise Refusal(f"“{name}” takes no argument.")
    else:
        pattern, words = ARG_KINDS[v.arg]
        if not arg and v.arg_required:
            raise Refusal(f"“{name}” needs {words}.")
        if arg and not pattern.match(arg):
            raise Refusal(f"“{arg}” is not {words}.")
        if arg and v.arg == "address:port":
            _place_of(arg)
    return name, arg


def programs(verb: str, arg: str = "", system: str = SYSTEM) -> List[List[str]]:
    """Every argv that would answer `verb` with `arg` on `system`, best first,
    or `Refusal`. Pure."""
    name, arg = question(verb, arg)
    argv = VERBS[name].build(system, arg)
    if not argv:
        raise Refusal(f"“{name}” is not something {system or 'this system'} answers here.")
    return argv if isinstance(argv[0], list) else [argv]


def check(verb: str, arg: str = "", system: str = SYSTEM) -> List[str]:
    """The argv for `verb` with `arg` on `system`, or `Refusal`. Pure."""
    return programs(verb, arg, system)[0]


def verbs() -> List[Dict[str, object]]:
    """The table, for `GET /diag` with no verb and for the model."""
    return [{"verb": v.name, "says": v.says, "arg": v.arg,
             "arg_words": ARG_KINDS[v.arg][1] if v.arg else None,
             "required": v.arg_required, "area": AREAS[v.area]}
            for area in AREAS for v in VERBS.values() if v.area == area]


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n… [{len(text) - MAX_OUTPUT_CHARS} more characters]"


def _env() -> Dict[str, str]:
    """The process's own environment, narrowed to what the verbs need: a
    path, a locale and a home. Nothing a caller sent is in it."""
    keep = ("PATH", "SystemRoot", "SYSTEMROOT", "windir", "HOME", "USERPROFILE", "TEMP", "TMP")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    if SYSTEM != "Windows":     # an account signing in over SSH often has no sbin, where half of these live
        have = [p for p in env.get("PATH", "").split(":") if p]
        env["PATH"] = ":".join(have + [p for p in ("/usr/local/sbin", "/usr/local/bin", "/usr/sbin", "/usr/bin", "/sbin", "/bin") if p not in have])
    env["LC_ALL"] = "C.UTF-8" if SYSTEM == "Linux" else env.get("LC_ALL", "C")
    env["SYSTEMD_COLORS"] = "0"
    env["SYSTEMD_PAGER"] = ""
    return env


def _asker(run_: Callable[..., "subprocess.CompletedProcess"]) -> Ask:
    """How a function here asks a program: with the same environment, no shell,
    and its own few seconds."""
    def ask(argv: List[str], seconds: float = 8, sent: Optional[str] = None) -> Tuple[str, int]:
        given = {"input": sent} if sent is not None else {"stdin": subprocess.DEVNULL}
        try:
            done = run_(argv, capture_output=True, text=True, timeout=seconds, env=_env(), shell=False, errors="replace", **given)
        except FileNotFoundError:
            return f"{argv[0]} is not installed on this host.", 127
        except subprocess.TimeoutExpired:
            return f"{argv[0]} did not answer within {round(seconds)} seconds.", 124
        except OSError as e:
            return f"{argv[0]} could not start: {type(e).__name__}", 126
        return (done.stdout or "") or (done.stderr or ""), done.returncode
    return ask


def _is_root() -> bool:
    return not hasattr(os, "geteuid") or os.geteuid() == 0


def _as_root(verb: str, arg: str, run_: Callable[..., "subprocess.CompletedProcess"]) -> Optional[Dict[str, object]]:
    """The same question asked by this file as root, where the setup allows that;
    None where it does not, and the question is asked as this account."""
    if _is_root() or not os.path.exists(ROOT_MARK):
        return None
    try:
        done = run_(["sudo", "-n", SELF, "--root", verb] + ([arg] if arg else []), capture_output=True, text=True,
                    timeout=TIMEOUT_SECONDS + 5, env=_env(), shell=False, stdin=subprocess.DEVNULL, errors="replace")
        answer = json.loads((done.stdout or "").strip().splitlines()[-1])
    except (OSError, subprocess.TimeoutExpired, ValueError, IndexError):
        return None
    return answer if isinstance(answer, dict) and "allowed" in answer else None


def run(verb: str, arg: str = "", *, runner: Callable[..., "subprocess.CompletedProcess"] = None) -> Dict[str, object]:
    """Ask one question. Never raises; `allowed` False carries the sentence."""
    verb, arg = named(verb), str(arg or "").strip()
    try:
        asks = programs(verb, arg)
    except Refusal as no:
        return {"allowed": False, "error": str(no)}
    run_ = runner or subprocess.run
    v = VERBS[verb]
    if v.root:
        answer = _as_root(verb, arg, run_)
        if answer is not None:
            return answer
    # A question only root can answer whole says so when it came back short.
    short = {"needs_root": True} if v.root and not _is_root() else {}
    if v.here and asks[0][0] == "(this table)":
        try:
            said, code = v.here(_asker(run_), arg)
        except Exception as e:  # noqa: BLE001 — a file or program that says something new is an answer not read, not a crash
            said, code = f"The answer could not be read ({type(e).__name__}).", 1
        return {"allowed": True, "verb": verb, "exit_code": code, "output": _truncate(said), "stderr": "", **(short if code not in (0, 127) else {})}
    missing = []
    for argv in asks:
        try:
            done = run_(argv, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                        env=_env(), shell=False, stdin=subprocess.DEVNULL, errors="replace")
        except FileNotFoundError:
            missing.append(argv[0])
            continue
        except subprocess.TimeoutExpired:
            return {"allowed": True, "verb": verb, "exit_code": 124, "timed_out": True,
                    "output": "", "stderr": f"{argv[0]} did not answer within {TIMEOUT_SECONDS} seconds."}
        except OSError as e:
            return {"allowed": True, "verb": verb, "exit_code": 126, "output": "",
                    "stderr": f"{argv[0]} could not start: {type(e).__name__}"}
        return {"allowed": True, "verb": verb, "exit_code": done.returncode,
                "output": _truncate(done.stdout or ""), "stderr": _truncate(done.stderr or ""), **(short if done.returncode else {})}
    names = list(dict.fromkeys(missing))
    return {"allowed": True, "verb": verb, "exit_code": 127, "output": "",
            "stderr": (f"{names[0]} is not installed on this host." if len(names) == 1
                       else f"none of {', '.join(names)} is installed on this host.")}


def parse_line(line: str) -> Sequence[str]:
    """`verb [arg]` from an SSH forced command's `SSH_ORIGINAL_COMMAND`. Split
    on whitespace only: there are no quotes to honour, because no argument may
    hold a space."""
    words = str(line or "").split()
    if len(words) > 2:
        raise Refusal("A diagnose question is a verb and at most one argument.")
    return (words + ["", ""])[:2]


def main(argv: Optional[Sequence[str]] = None) -> int:
    """The forced command for an SSH certificate's diagnose principal (`H2`):
    `ForceCommand python3 -m netagent.diag`. Prints one JSON object."""
    args = list(sys.argv[1:] if argv is None else argv)
    if args[:1] == ["--root"]:
        # This file, asked by itself through the one sudo rule the setup made. Only
        # a question the table marks is asked as root.
        verb, arg = (args[1:] + ["", ""])[:2]
        if not _is_root() or len(args) > 3 or not (named(verb) in VERBS and VERBS[named(verb)].root):
            print(json.dumps({"allowed": False, "error": "That is not a question asked as root here."}))
            return 2
        print(json.dumps(run(verb, arg)))
        return 0
    line = " ".join(args) if args else os.environ.get("SSH_ORIGINAL_COMMAND", "")
    if not line.strip():
        print(json.dumps({"verbs": verbs()}))
        return 0
    try:
        verb, arg = parse_line(line)
    except Refusal as no:
        print(json.dumps({"allowed": False, "error": str(no)}))
        return 2
    result = run(verb, arg)
    print(json.dumps(result))
    return 0 if result.get("allowed") else 2


if __name__ == "__main__":
    raise SystemExit(main())
