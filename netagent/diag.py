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
"""
from __future__ import annotations

import json
import os
import platform
import re
import subprocess
import sys
from typing import Callable, Dict, List, NamedTuple, Optional, Sequence

TIMEOUT_SECONDS = 20
MAX_OUTPUT_CHARS = 12_000

SYSTEM = platform.system()  # "Linux", "Darwin", "Windows", "FreeBSD", ...

# What an argument may look like, per kind. A unit, a container and a disk
# are names; nothing here takes a path, a flag or a second word.
_UNIT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9@._:-]{0,127}$")
_CONTAINER = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
_DISK = re.compile(r"^(sd[a-z]{1,2}|nvme[0-9]{1,2}n[0-9]{1,2}|vd[a-z]{1,2}|hd[a-z]|xvd[a-z]{1,2})$")
_SINCE = re.compile(r"^([1-9][0-9]{0,3})([mhd])$")
_LINES = re.compile(r"^([1-9][0-9]{0,2})$")
_DOOR = re.compile(r"^((?:\d{1,3}\.){3}\d{1,3}|\[[0-9a-fA-F:]{2,39}\]):([1-9][0-9]{0,4})$")

ARG_KINDS = {
    "unit": (_UNIT, "a service name, like nginx or nginx.service"),
    "container": (_CONTAINER, "a container's name or id"),
    "disk": (_DISK, "a disk's name under /dev, like sda or nvme0n1"),
    "since": (_SINCE, "a time back, like 30m, 6h or 2d"),
    "lines": (_LINES, "a number of lines from 1 to 999"),
    "door": (_DOOR, "an address and a port, like 192.0.2.10:443"),
}


class Verb(NamedTuple):
    name: str
    says: str                      # one line for the model and the card
    arg: Optional[str]             # a key of ARG_KINDS, or None
    arg_required: bool
    build: Callable[[str, str], Optional[List[str]]]   # (system, arg) -> argv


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


class Refusal(Exception):
    """A sentence: why this question was not asked."""


def check(verb: str, arg: str = "", system: str = SYSTEM) -> List[str]:
    """The argv for `verb` with `arg` on `system`, or `Refusal`. Pure."""
    name = str(verb or "").strip().lower()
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
    argv = v.build(system, arg)
    if not argv:
        raise Refusal(f"“{name}” is not something {system or 'this system'} answers here.")
    return argv


def verbs() -> List[Dict[str, object]]:
    """The table, for `GET /diag` with no verb and for the model."""
    return [{"verb": v.name, "says": v.says, "arg": v.arg,
             "arg_words": ARG_KINDS[v.arg][1] if v.arg else None,
             "required": v.arg_required} for v in VERBS.values()]


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n… [{len(text) - MAX_OUTPUT_CHARS} more characters]"


def _env() -> Dict[str, str]:
    """The process's own environment, narrowed to what the verbs need: a
    path, a locale and a home. Nothing a caller sent is in it."""
    keep = ("PATH", "SystemRoot", "SYSTEMROOT", "windir", "HOME", "USERPROFILE", "TEMP", "TMP")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    env["LC_ALL"] = "C.UTF-8" if SYSTEM == "Linux" else env.get("LC_ALL", "C")
    env["SYSTEMD_COLORS"] = "0"
    env["SYSTEMD_PAGER"] = ""
    return env


def run(verb: str, arg: str = "", *, runner: Callable[..., "subprocess.CompletedProcess"] = None) -> Dict[str, object]:
    """Ask one question. Never raises; `allowed` False carries the sentence."""
    try:
        argv = check(verb, arg)
    except Refusal as no:
        return {"allowed": False, "error": str(no)}
    run_ = runner or subprocess.run
    try:
        done = run_(argv, capture_output=True, text=True, timeout=TIMEOUT_SECONDS,
                    env=_env(), shell=False, stdin=subprocess.DEVNULL, errors="replace")
    except FileNotFoundError:
        return {"allowed": True, "verb": verb, "exit_code": 127,
                "output": "", "stderr": f"{argv[0]} is not installed on this host."}
    except subprocess.TimeoutExpired:
        return {"allowed": True, "verb": verb, "exit_code": 124, "timed_out": True,
                "output": "", "stderr": f"{argv[0]} did not answer within {TIMEOUT_SECONDS} seconds."}
    except OSError as e:
        return {"allowed": True, "verb": verb, "exit_code": 126, "output": "",
                "stderr": f"{argv[0]} could not start: {type(e).__name__}"}
    return {"allowed": True, "verb": verb, "exit_code": done.returncode,
            "output": _truncate(done.stdout or ""), "stderr": _truncate(done.stderr or "")}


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
