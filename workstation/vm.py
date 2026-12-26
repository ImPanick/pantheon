# SPDX-License-Identifier: AGPL-3.0-or-later
"""The VM backend: a machine of their own for each person — `P20-07`.

    python3 -m workstation.vm        # what `vm.Dockerfile` runs, under `docker/workstation-vm.yml`

**WHY A MACHINE PER PERSON, NOT ONE VM FOR EVERYONE.** `D-2026-09-30-03` made
"one per person" one Unix account inside one container, and named the VM
backend as *the stronger wall between people when that matters*. One VM with
an account per person would be the same wall as the container — Unix
permissions — around a different kernel: with `sudo` on (the default) one
person's agent is root in it and reads the others' homes, exactly as in the
container. So each person gets a VM of their own, made from one Ubuntu image,
and the wall between two people is a hypervisor. A side effect the container
cannot offer: *Reset to clean* is a fresh machine, not a fresh home, so it also
takes back what a root agent did outside its home.

**ONE PROTOCOL, AND PANTHEON NEVER KNOWS.** This process answers
`workstation/protocol.py` on port 7040 through `agentd`'s own HTTP layer (the
token, the bounds and the error shapes are that file's, once), and forwards
each person's routes to the daemon inside that person's machine — the same
`agentd` with `--system ubuntu --backend vm`. `health`, `config` and `account`
are answered here: `account` looks at the disks without starting anything
(`B959`). A machine starts on its person's first call and the call waits for it
(`protocol.MACHINE_START_S`, which the client honours for a `vm` backend only).

**WHAT EACH MACHINE IS GIVEN, AND WHAT IT IS NOT.** A copy-on-write disk over
the shared image; QEMU's user-mode network (outbound only, through this
container's network; nothing reaches the machine except the one forwarded port,
bound to this container's loopback); and a small read-only app disk made at
each start with the daemon's code and **that machine's own token** — never
Pantheon's. A person who is root in their machine can read their token and
reach the other machines' forwarded ports through QEMU's host alias, and every
one of them refuses it. Pantheon's token is checked here and never leaves.

**OR ONE MACHINE SEVERAL PEOPLE SHARE, WHEN THE ADMIN SAYS SO.** The owner
(2026-11-17): a lean install should not need a VM per person, and a large one
should be able to give its power users one. So a person is *placed*
(`protocol.PLACEMENTS`): a machine of their own, as above, or an account on
the one shared machine (`protocol.SHARED_MACHINE`), made the first time they
use it, by that machine's daemon, the way the container makes one. The
admin's default is for people who have no workstation yet, and an admin may
place any one person either way; a person stays where their workstation was
made unless the admin moves them (`placement_of`). The wall between two
people on the shared machine is Unix permissions, so `sudo` is off in it and
stays off whatever the admin chose for machines of their own — the host
never asks it on, and the machine's daemon refuses it (`UbuntuSystem
.sudo_locked_off`). Each person's processes are hidden from the others
(`/proc` `hidepid`), and the projects root is shared into it with each
person's folder theirs and Pantheon's group's alone, as in the container.

**THE IMAGE.** Made once, on the first start, from Ubuntu's cloud image (in the
container image, its checksum verified against Ubuntu's signed list at build):
a cloud-init seed writes `provision.sh` and `vm-guest.sh` into it and runs
them — the same list the container image is built from (`Law 14`) — then it
powers off. The serial console's last word says whether it worked. A new
Pantheon whose provisioning changed makes a new image; machines made from the
old one keep it until they are reset (a disk cannot change its base).

**KVM WHEN THE HOST HAS IT, TCG WHEN IT DOES NOT, AND SAID.** `/dev/kvm` is
opened if it is there; if it is not, it is made (`mknod`, a capability Docker
grants by default) and opened, which works exactly when the host has KVM and
the compose overlay's one device-cgroup rule lets this container use it. No
`privileged`, no device list that fails to start on a host without KVM.
`health.machine.accel` says which, and the panel says what TCG costs.

Standard library only, nothing from Pantheon (the package's rule); QEMU,
`qemu-img` and `genisoimage` are in `vm.Dockerfile`.
"""
from __future__ import annotations

import argparse
import base64
import collections
import contextlib
import errno
import hashlib
import http.client
import json
import logging
import os
import queue
import secrets
import shutil
import signal
import socket
import stat
import subprocess
import sys
import threading
import types
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from workstation import own_images as OI
from workstation import protocol as P
from workstation import service
from workstation.agentd import (
    System, Workstation, WorkstationError, load_or_create_token, make_server, read_stamp,
    replace_folder, write_stamp,
)

logger = logging.getLogger("pantheon.workstation.vm")

PACKAGE_DIR = Path(__file__).resolve().parent
DEFAULT_STATE = Path("/var/lib/pantheon-workstation-vm")
DEFAULT_BASE_IMAGE = Path("/opt/pantheon-workstation/vm/ubuntu-cloud.img")
DEFAULT_PAYLOAD = Path("/opt/pantheon-workstation/payload")

APP_LABEL = "PWSAPP"
APP_MOUNT = "/opt/pantheon-workstation/app"
# `B1427`. A person's projects folder, shared into their machine (virtio-9p):
# this host's `<projects>/<their folder>` — one folder, never the root, so the
# hypervisor wall the VM backend exists for holds — at the same path inside, so
# what an agent builds in its machine is in Pantheon's `data/projects/<folder>`.
# The machine learns its folder's name from `PROJECTS_FOLDER_FILE` on the app
# disk and mounts the tag at start (`workstation/__main__.mount_project_share`).
PROJECTS_TAG = "pantheon-projects"
PROJECTS_FOLDER_FILE = "projects-folder"
# Placement (the owner, 2026-11-17): what a SHARED machine's app disk says
# (`workstation/__main__.py` reads both by these names) — that several people
# have an account in it, and the group their projects folders are given to.
SHARED_MACHINE_FILE = "shared-machine"
PROJECTS_GID_FILE = "projects-gid"
PROVISION_DIR = "/opt/pantheon-workstation/provision"
IMAGE_READY = "PANTHEON-WORKSTATION-IMAGE-READY"
IMAGE_FAILED = "PANTHEON-WORKSTATION-IMAGE-FAILED"
# What `vm-guest.sh` and `provision.sh` read from the payload directory: the
# two scripts, and every file under these folders (listed by walking them,
# so a file added to the skeleton is not one more list to remember).
PAYLOAD_SCRIPTS = ("provision.sh", "vm-guest.sh")
PAYLOAD_DIRS = ("firefox", "skel", "desktop")  # `D-2026-10-31-02`: the desktop's look


def payload_files(payload: Path) -> List[str]:
    """The payload's files, relative, in a stable order."""
    rels = list(PAYLOAD_SCRIPTS)
    for folder in PAYLOAD_DIRS:
        rels += sorted(str(p.relative_to(payload)) for p in (payload / folder).rglob("*")
                       if p.is_file())
    return rels
KVM_MAJOR, KVM_MINOR = 10, 232  # the kernel's fixed misc-device number for /dev/kvm

# Environment the launcher reads, all optional.
ENV = {
    "memory": "PANTHEON_WORKSTATION_VM_MEMORY_MIB",
    "cpus": "PANTHEON_WORKSTATION_VM_CPUS",
    "disk": "PANTHEON_WORKSTATION_VM_DISK_GIB",
    "accel": "PANTHEON_WORKSTATION_VM_ACCEL",
    # `B979`: minutes a machine may sit unused before it is powered off (0:
    # never), and how many may run at once (`auto`: what the memory holds).
    "idle": "PANTHEON_WORKSTATION_VM_IDLE_MIN",
    "max_running": "PANTHEON_WORKSTATION_VM_MAX_RUNNING",
    # `at_start` (the default): the image is made when this host starts.
    # `on_first_use`: only once Pantheon asks for a machine — the switch
    # turned on (its `config`) or a person's first call — so an install that
    # ships this host and never turns the workstation on never makes one.
    "image_when": "PANTHEON_WORKSTATION_VM_IMAGE",
    # Build-time knobs for making the image, like the container image's
    # `APT_MIRROR` and `build-ca` (`provision.sh`). None stays in the image.
    "apt_mirror": "PANTHEON_WORKSTATION_VM_APT_MIRROR",
    "apt_proxy": "PANTHEON_WORKSTATION_VM_APT_PROXY",
    "apt_ca": "PANTHEON_WORKSTATION_VM_APT_CA",
}
DEFAULT_MEMORY_MIB = 2048
# Automatic (nothing chosen in Settings, nothing in `.env`): room for the
# phone — its 8 GiB plus the 1536 MiB its pre-check keeps for the desktop, and
# what the guest kernel keeps for itself — where the host still has
# `PHONE_ROOM_HOST_KEEPS_MIB` left over; the old 2 GiB where it would not.
# Free page reporting (`qemu_argv`) means a machine this size holds on the host
# about what its guest uses, not the whole of it.
PHONE_ROOM_MEMORY_MIB = 10240
PHONE_ROOM_HOST_KEEPS_MIB = 16384
# Under KVM a machine smaller than that is given the phone's memory only while
# Android runs: a virtio-mem device sized for it, plugged at zero, grown by the
# VM host before the phone starts and shrunk after it stops (`VmStation.phone`).
# Its size is the phone's 8 GiB plus the 1536 MiB its pre-check keeps for the
# desktop (`workstation/phone.py`), so a 2 GB desktop with it plugged in passes
# that check. A host gives it where, with the room plugged in, it still keeps
# `PHONE_ROOM_HOTPLUG_HOST_KEEPS_MIB` for itself (`phone_room_fits`).
PHONE_ROOM_HOTPLUG_MIB = 8192 + 1536
PHONE_ROOM_HOTPLUG_HOST_KEEPS_MIB = 4096
PHONE_ROOM_MEMDEV = "phone-mem"
PHONE_ROOM_DEVICE = "phone-mem-dev"
#: On the app disk: the room the host gave this machine, in MiB, so the guest's
#: phone counts it before it is plugged in (`workstation/__main__.py`).
PHONE_ROOM_FILE = "phone-room-mib"
#: How long the host waits for the guest to take the memory it plugged in.
PHONE_ROOM_WAIT_S = 60.0
DEFAULT_CPUS = 2
DEFAULT_DISK_GIB = 20
# Making the image installs the desktop, the tools and Firefox inside the VM.
# Measured `P20-07`: see the row. Generous, because TCG is that slow.
IMAGE_TIMEOUT_S = 4 * 3600.0
# Room to make it in: Ubuntu's image copied, then grown by the provisioning to
# 2.5 GB measured (`P20-07`), with headroom for apt's downloads.
IMAGE_NEEDS_BYTES = 5 * 10**9
STOP_GRACE_S = 90.0

# ── `B979`: a machine nobody uses is powered off ─────────────────────────────
#
# A running machine keeps its memory: measured `P20-07`, 760 MiB resident for
# a 2048 MiB machine under TCG after five idle minutes — until the host
# restarted, and nothing capped how many ran. So a machine with no request in
# flight and none for `PANTHEON_WORKSTATION_VM_IDLE_MIN` minutes is powered off
# cleanly (`Machine.stop`, ACPI then QMP `quit`), its disk kept: the next call
# boots it, as the first one did. A program left running in it stops with it
# — the protocol has no command running past its answer, and the panel says the
# machine is off. The time is the operator's, in `.env` beside the machine's
# memory and CPUs, because it is the host's capacity that it trades against;
# `health.machines` says what it is.
#
# And at most `PANTHEON_WORKSTATION_VM_MAX_RUNNING` machines run at once. The
# default is what the host's memory holds — its memory (the container's cgroup
# limit when lower) less `MEMORY_RESERVE_MIB` for the host itself and
# Pantheon, over each machine's — and never less than one; a machine past it
# is refused with a sentence naming the limit and when one frees up.
DEFAULT_IDLE_STOP_MIN = 30
MEMORY_RESERVE_MIB = 2048
HOUSEKEEPING_S = 30.0


# ── `B984`: each machine keeps its host's time ───────────────────────────────
#
# `vm-guest.sh` masks systemd-timesyncd: it calls ntp.ubuntu.com (measured
# `P20-07`), which nobody chose (`Law 16`). The guest kernel takes the time
# from QEMU's RTC at boot and then keeps its own, which under TCG can drift.
# The reference that phones nowhere is this host's own clock, and there are
# three ways to give it to a machine:
#
#   * the RTC — QEMU drives it from the host's clock, but sets it from
#     `time()` in whole seconds when the machine starts (`rtc_set_date_from_
#     host`, hw/rtc/mc146818rtc.c, read 2026-10-01), so it runs up to a second
#     behind the host for the machine's life: "within a second" at best;
#   * QEMU's guest agent (`guest-set-time`) — exact, but not in the machine
#     image, and adding it is a new image that running machines get only when
#     they are reset;
#   * the daemon in the machine, over its forwarded port and its own token —
#     the one channel the host already has to every machine, under every
#     network mode (`restrict=on` keeps forwarded ports). Chosen.
#
# The host reads the machine's clock (`protocol.ROUTES["clock"]`) between two
# readings of its own and takes the middle, as NTP does: the error is at most
# half the round trip, and a round trip over `CLOCK_MAX_RTT_S` measures nothing
# and changes nothing. A machine surely more than `CLOCK_STEP_S` out (beyond
# that half round trip) is stepped — when
# it starts, and every `CLOCK_SYNC_S` after by the housekeeping thread. That is
# not a use: keeping a machine's time never keeps it from being powered off.
CLOCK_SYNC_S = 60.0
CLOCK_STEP_S = 0.25
CLOCK_MAX_RTT_S = 1.0


def idle_stop_from_env(raw: str) -> Optional[float]:
    """Seconds, from the minutes in `PANTHEON_WORKSTATION_VM_IDLE_MIN`; None
    for 0 (never). Empty is the default."""
    raw = (raw or "").strip()
    if not raw:
        return DEFAULT_IDLE_STOP_MIN * 60.0
    if not raw.isdigit() or int(raw) > 7 * 24 * 60:
        raise SystemExit(f"{ENV['idle']} is a whole number of minutes from 0 (never) to "
                         f"{7 * 24 * 60}.")
    return int(raw) * 60.0 or None


def host_cpus(cpu_max: Path = Path("/sys/fs/cgroup/cpu.max")) -> Optional[int]:
    """The processors this host's machines share: the ones this process may
    run on (a server's cpuset, a container's `--cpuset-cpus`), or fewer when
    this container's cgroup quota (`--cpus`) allows fewer. Every one by
    default; the pool an admin may make smaller (`Fleet.set_cpus_max`). None
    when the count cannot be read."""
    try:
        count: Optional[int] = len(os.sched_getaffinity(0))
    except (AttributeError, OSError):
        count = os.cpu_count()
    if not isinstance(count, int) or count <= 0:
        return None
    try:
        quota, period = cpu_max.read_text().split()[:2]
        if quota.isdigit() and period.isdigit() and int(period) > 0:
            count = min(count, max(1, -(-int(quota) // int(period))))
    except (OSError, ValueError):
        pass  # no cgroup v2 quota to read: the processors it may run on are the answer
    return count


def host_memory_mib(meminfo: Path = Path("/proc/meminfo"),
                    cgroup: Path = Path("/sys/fs/cgroup/memory.max")) -> Optional[int]:
    """The memory this host's machines share, in MiB: the machine's, or this
    container's cgroup limit when it is lower. None when neither can be read."""
    total = None
    try:
        for line in meminfo.read_text().splitlines():
            if line.startswith("MemTotal:"):
                total = int(line.split()[1]) // 1024
                break
    except (OSError, ValueError, IndexError):
        total = None
    try:
        limit = cgroup.read_text().strip()
        if limit.isdigit():
            capped = int(limit) // (1024 * 1024)
            total = capped if total is None else min(total, capped)
    except OSError:
        pass  # no cgroup v2 limit to read: the machine's memory is the answer
    return total


def phone_room_fits(total_mib: Optional[int], memory_mib: int) -> bool:
    """Whether a host of `total_mib` can plug the phone's room into a machine
    of `memory_mib` and keep `PHONE_ROOM_HOTPLUG_HOST_KEEPS_MIB` for itself.
    True when the host's memory cannot be read: the phone's own check inside
    the machine still says so if the memory is not there."""
    if total_mib is None:
        return True
    return total_mib - memory_mib - PHONE_ROOM_HOTPLUG_MIB >= PHONE_ROOM_HOTPLUG_HOST_KEEPS_MIB


def auto_memory_mib(total_mib: Optional[int], *, phone_room: bool = False) -> int:
    """A machine's memory when nobody chose one: the plain desktop where the
    phone's memory is plugged in while Android runs (`phone_room`); else room
    for the phone on a host that can spare it, else `DEFAULT_MEMORY_MIB` —
    and that too when the host's memory cannot be read, rather than a number
    made up."""
    if phone_room:
        return DEFAULT_MEMORY_MIB
    if total_mib is not None and total_mib - PHONE_ROOM_MEMORY_MIB >= PHONE_ROOM_HOST_KEEPS_MIB:
        return PHONE_ROOM_MEMORY_MIB
    return DEFAULT_MEMORY_MIB


def max_running_from_env(raw: str, memory_mib: int, total_mib: Optional[int]) -> Optional[int]:
    """`PANTHEON_WORKSTATION_VM_MAX_RUNNING`: a number (0: no limit), or `auto`
    / empty for what the memory holds — None when the memory cannot be read,
    rather than a number made up."""
    raw = (raw or "").strip().lower()
    if raw in ("", "auto"):
        if total_mib is None:
            return None
        return max(1, (total_mib - MEMORY_RESERVE_MIB) // max(1, int(memory_mib)))
    if not raw.isdigit() or int(raw) > 1024:
        raise SystemExit(f"{ENV['max_running']} is auto, or a whole number of machines from 0 "
                         "(no limit) to 1024.")
    return int(raw) or None


# `B992`: how much of the network each mode leaves (narrowest last), who holds
# each on this backend, and what a machine that cannot hold *internet* is told.
_NETWORK_WIDTH = {"full": 0, "internet": 1, "none": 2}
_HOLDER = {"none": "hypervisor", "internet": "accounts", "full": "none"}
INTERNET_UNHELD_SENTENCE = (
    "Your workstation machine cannot hold the network an admin chose (internet only): it was "
    "made from an older image without the rules for it, so it was not started. Reset your "
    "workstation to make it from the current image.")


# Placement: what a person on the shared machine is told when they choose
# processors (`Fleet.machine_cpus`), and when something only a machine of
# one's own has is asked of theirs.
SHARED_CPUS_SENTENCE = ("Your workstation is an account on the machine several people share, "
                        "which has every processor this workstation makes available to a "
                        "machine. Ask an admin for a machine of your own to choose its "
                        "processors.")
SHARED_NOT_OWN = "Your workstation is an account on the shared machine, not a machine of your own."

# Power (`protocol.ROUTES["power"]`).
POWERED_OFF = "Your VM is powered off. Power it on to use it."
RESTARTED = ("Your VM restarted while that was running, and is up again. Whether that last step "
             "finished isn't known: look before doing it again.")
FRESH_AT_EVERY_START = ("This VM starts from its image every time it is powered on, so turning it off or "
                        "restarting it erases what is in it. Only the person can do that, from the VM "
                        "window's menu.")
#: The routes that only look, or that do the same thing twice over: asked again
#: once a machine that restarted under them is back.
LOOKS_ONLY = frozenset({"ensure", "screenshot", "marks", "read", "list", "proc_list", "search",
                        "desktop", "browser_screen", "control", "names", "power"})


def _minutes(seconds: float) -> str:
    n = max(1, round(seconds / 60))
    return "1 minute" if n == 1 else f"{n} minutes"


# ── what the host can do ─────────────────────────────────────────────────────

def choose_accel(dev: Path = Path("/dev/kvm"), *, want: str = "auto",
                 mknod: Optional[Callable] = None, opener: Callable = os.open) -> Tuple[str, str]:
    """`(accel, why)`: `kvm` when /dev/kvm opens, `tcg` with the reason when not.

    A missing node is made first: inside a container the node is absent
    unless passed in, but the kernel's device is not, and the compose
    overlay's device-cgroup rule (`c 10:232 rwm`) is what permits opening
    it. On a host without KVM the open fails and the answer is TCG, said."""
    if want == "tcg":
        return "tcg", "TCG was asked for."
    if not os.path.exists(dev):
        # Diagnostics and protocol tests may import this module on Windows.
        # Linux's device-node API is needed only when a node must be made;
        # absent support means no KVM, not an import-time AttributeError.
        make_node = mknod or getattr(os, "mknod", None)
        make_device = getattr(os, "makedev", None)
        if make_node is None or make_device is None:
            why = f"there is no {dev} and this operating system cannot make a Linux KVM device"
            if want == "kvm":
                raise WorkstationError("unavailable", f"KVM was asked for, but {why}.")
            return "tcg", f"No KVM: {why}."
        try:
            make_node(str(dev), stat.S_IFCHR | 0o660, make_device(KVM_MAJOR, KVM_MINOR))
        except OSError as e:
            if e.errno != errno.EEXIST:
                why = f"there is no {dev} and it could not be made ({e.strerror or e})"
                if want == "kvm":
                    raise WorkstationError("unavailable", f"KVM was asked for, but {why}.")
                return "tcg", f"No KVM: {why}."
    try:
        fd = opener(str(dev), os.O_RDWR | getattr(os, "O_CLOEXEC", 0))
    except OSError as e:
        why = {errno.ENXIO: "the host kernel has no KVM device",
               errno.ENODEV: "the host kernel has no KVM device",
               errno.ENOENT: "the host has no KVM",
               errno.EPERM: "this container may not use it",
               errno.EACCES: "this container may not use it"}.get(e.errno, e.strerror or str(e))
        if want == "kvm":
            raise WorkstationError("unavailable", f"KVM was asked for, but {dev} did not open: {why}.")
        return "tcg", f"No KVM: {dev} did not open ({why}). Machines run emulated, which is slow."
    os.close(fd)
    return "kvm", f"KVM: {dev} opened."


def qemu_argv(*, name: str, accel: str, cpus: int, memory_mib: int, disk: Path,
              iso: Optional[Path], console: Path, qmp: Path,
              forward: Optional[Tuple[str, int]] = None,
              dump: Optional[Path] = None, qemu: str = "qemu-system-x86_64",
              restrict: bool = False, share: Optional[Path] = None,
              hotplug_mib: int = 0, screen: bool = False, cdrom: Optional[Path] = None,
              disk_if: str = "virtio", nic: str = "virtio-net-pci",
              reboots: bool = True) -> List[str]:
    """One machine's command line. No display device (the desktop is Xvfb
    inside), no default devices, the serial console to a file, one virtio
    disk, the read-only seed or app disk (`iso`), user-mode network with at most one
    port forwarded to this container's loopback, and a QMP socket to power it
    off cleanly.

    Own images (`OwnImageMachine`), added: `screen` gives the machine a
    display device and an absolute pointer, because QEMU's screen and input
    are the only way into an image with nothing of Pantheon's inside;
    `cdrom` boots an ISO read-only as a CD, before the disk; `disk_if` and
    `nic` name devices an image of anyone's choosing has drivers for."""
    if accel not in P.ACCELS:
        raise ValueError(f"accel is one of {P.ACCELS}")
    # `reboots=False`, a person's own machine: `sudo reboot` inside it ends this
    # QEMU, and the host starts it again as it starts any machine (`Fleet.ready`)
    # — with its settings, its network rules and its clock, which a machine that
    # restarted behind the host's back came up without.
    argv = [qemu, "-name", name, "-nodefaults", "-no-user-config",
            "-machine", "q35", "-accel", "kvm" if accel == "kvm" else "tcg,thread=multi,tb-size=256",
            "-cpu", "host" if accel == "kvm" else "max",
            "-smp", str(int(cpus)),
            "-m", (f"{int(memory_mib)},maxmem={int(memory_mib) + int(hotplug_mib)}M"
                   if hotplug_mib else str(int(memory_mib))),
            "-display", "none", "-serial", f"file:{console}",
            "-rtc", "base=utc,driftfix=slew",
            "-drive", f"if={disk_if},file={disk},format=qcow2,discard=unmap",
            "-device", "virtio-rng-pci",
            # Pages the guest frees go back to the host (QEMU 5.1+, Linux
            # 5.7+; the image is Noble's 8.2 and 6.8). Without it a machine
            # that once touched its memory holds all of it until it powers off.
            "-device", "virtio-balloon-pci,free-page-reporting=on",
            "-qmp", f"unix:{qmp},server=on,wait=off"]
    if not reboots:
        argv.append("-no-reboot")
    if hotplug_mib:
        # The phone's memory, plugged in only while Android runs (QEMU 5.1+,
        # Linux 5.8+): reserved by nothing until the guest is asked to take it.
        argv += ["-object", f"memory-backend-ram,id={PHONE_ROOM_MEMDEV},size={int(hotplug_mib)}M",
                 "-device", f"virtio-mem-pci,id={PHONE_ROOM_DEVICE},memdev={PHONE_ROOM_MEMDEV},"
                            "requested-size=0"]
    if screen:
        # Plain VGA: every live ISO and installer drives it, where a
        # paravirtual display needs a driver the image may not have. The
        # tablet is an absolute pointer, so a click lands on the pixel the
        # picture shows; the keyboard is the board's own PS/2 one.
        argv += ["-device", "VGA", "-device", "qemu-xhci", "-device", "usb-tablet"]
    if cdrom is not None:
        # Read-only: the library's file is never written (`own_images`).
        argv += ["-drive", f"if=ide,media=cdrom,readonly=on,format=raw,file={cdrom}",
                 "-boot", "order=dc"]
    if iso is not None:
        # A read-only virtio disk, not a CD-ROM: udev labels a virtio disk as
        # soon as it is probed, where a CD-ROM's label waits on `cdrom_id`
        # finding media — and under TCG that missed the mount's deadline
        # (measured `P20-07`: "Dependency failed for /opt/pantheon-workstation/app").
        argv += ["-drive", f"if=virtio,file={iso},format=raw,readonly=on"]
    netdev = "user,id=net0"
    if restrict:
        # `B992`: the admin's *none*, held by QEMU itself (`Fleet.network_report`).
        netdev += ",restrict=on"
    if forward is not None:
        host, port = forward
        netdev += f",hostfwd=tcp:{host}:{int(port)}-:{P.DEFAULT_PORT}"
    argv += ["-netdev", netdev, "-device", f"{nic},netdev=net0"]
    if share is not None:
        # `B1427`. One folder. `security_model=none`: the machine's owners and
        # modes land on the host as they are (QEMU runs as root here), so the
        # folder reads in Pantheon like the container backend's does. A comma
        # would end the option; the folder names cannot hold one (`protocol`).
        if "," in str(share):
            raise ValueError(f"a projects folder path with a comma cannot be shared: {share}")
        argv += ["-virtfs", f"local,path={share},mount_tag={PROJECTS_TAG},"
                            "security_model=none,id=projects"]
    if dump is not None:
        # Every packet the machine sends or receives, for measuring what it
        # talks to (`Law 16`). Never on by default.
        argv += ["-object", f"filter-dump,id=dump0,netdev=net0,file={dump}"]
    return argv


def make_iso(out: Path, label: str, root: Path, *, keep_modes: bool,
             tool: str = "genisoimage") -> None:
    """An ISO 9660 disk of `root`. `keep_modes` records each file's real mode
    and owner (Rock Ridge `-R`), so a 0600 token stays root's inside the
    machine; otherwise everything is readable (`-r`), which is what a
    cloud-init seed wants."""
    argv = [tool, "-quiet", "-output", str(out), "-volid", label, "-joliet",
            "-R" if keep_modes else "-r", str(root)]
    done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        raise WorkstationError("unavailable", f"{tool} failed: "
                               f"{done.stderr.decode('utf-8', 'replace').strip()[-300:]}")


# ── the image every machine starts from ───────────────────────────────────────

def guest_unit() -> str:
    """The daemon's unit inside each machine (`workstation/service.py`): its
    code and its token from the app disk, `--backend vm`."""
    argv = service.exec_argv(backend="vm", token_file=f"{APP_MOUNT}/token")
    return service.unit(description="Pantheon workstation daemon (VM backend, P20-07)",
                        workdir=APP_MOUNT, argv=argv, requires_mounts=APP_MOUNT)


def payload_digest(payload: Path, base_digest: str) -> str:
    """What decides an image: Ubuntu's image, the provisioning files and the
    unit. The daemon's code is not in it — it comes on the app disk at every
    start — so a code change needs no new image."""
    h = hashlib.sha256()
    h.update(base_digest.encode())
    for rel in payload_files(payload):
        h.update(rel.encode() + b"\0" + (payload / rel).read_bytes() + b"\0")
    h.update(guest_unit().encode())
    return h.hexdigest()


def image_user_data(payload: Path, *, apt_mirror: str = "", apt_proxy: str = "",
                    apt_ca: Optional[bytes] = None) -> str:
    """The cloud-init seed that makes the image. JSON after the `#cloud-config`
    header — JSON is YAML, and the standard library writes it.

    Nothing secret is in it: no token is in the image, ever."""
    files = []

    def put(rel: str, data: bytes, mode: str) -> None:
        files.append({"path": f"{PROVISION_DIR}/{rel}", "encoding": "b64",
                      "content": base64.b64encode(data).decode("ascii"),
                      "owner": "root:root", "permissions": mode})

    for rel in payload_files(payload):
        put(rel, (payload / rel).read_bytes(), "0755" if rel.endswith(".sh") else "0644")
    put("pantheon-workstation.service", guest_unit().encode(), "0644")
    env = []
    if apt_mirror:
        env.append(f"APT_MIRROR={apt_mirror}")
    if apt_proxy:
        env.append(f"APT_PROXY={apt_proxy}")
    if apt_ca:
        put("provision-ca.crt", apt_ca, "0644")
        env.append(f"PROVISION_CA={PROVISION_DIR}/provision-ca.crt")
    if env:
        put("provision.env", ("\n".join(env) + "\n").encode(), "0600")
    config = {
        # Nobody logs in: no default user, no password, no root login.
        "users": [],
        "disable_root": True,
        "ssh_pwauth": False,
        "package_update": False,
        "package_upgrade": False,
        "apt": {"preserve_sources_list": True},
        "write_files": files,
        "runcmd": [["sh", f"{PROVISION_DIR}/vm-guest.sh", "bake"]],
        "power_state": {"mode": "poweroff", "condition": True, "timeout": 120,
                        "message": "Pantheon workstation image made; powering off."},
    }
    return "#cloud-config\n" + json.dumps(config, indent=1) + "\n"


def image_meta_data(digest: str) -> str:
    return f"instance-id: pantheon-image-{digest[:16]}\nlocal-hostname: pantheon-workstation\n"


def read_verdict(console: Path) -> Optional[bool]:
    """True / False from the console's last word on the image, None if it
    said neither."""
    try:
        text = console.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    ok, failed = text.rfind(IMAGE_READY), text.rfind(IMAGE_FAILED)
    if ok < 0 and failed < 0:
        return None
    return ok > failed


def tail(path: Path, lines: int = 8) -> str:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    keep = [ln.strip() for ln in text.splitlines() if ln.strip()]
    return " | ".join(keep[-lines:])


def qmp_command(sock_path: Path, command: str, timeout: float = 5.0) -> bool:
    """Send one QMP command (`system_powerdown`, `quit`). False if the socket
    was not there to take it."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(sock_path))
            f = s.makefile("rwb")
            f.readline()  # the greeting
            for cmd in ("qmp_capabilities", command):
                f.write(json.dumps({"execute": cmd}).encode() + b"\n")
                f.flush()
                while True:
                    line = f.readline()
                    if not line:
                        return False
                    msg = json.loads(line)
                    if "return" in msg or "error" in msg:
                        break
            return True
    except (OSError, ValueError):
        return False


class QmpError(Exception):
    """QEMU refused a command, or was not there to take it."""


@contextlib.contextmanager
def qmp_session(sock_path: Path, timeout: float = 5.0):
    """One connection to QEMU's control socket, capabilities negotiated:
    yields `call(command, arguments=None)`, which answers what QEMU returned
    or raises `QmpError` with what it said. Events QEMU sends in between are
    skipped. Own images (`workstation/own_images.py`) send a whole typed
    sentence as many commands over one connection, not one connection each."""
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(timeout)
            s.connect(str(sock_path))
            f = s.makefile("rwb")
            f.readline()  # the greeting

            def call(command: str, arguments: Optional[Dict] = None):
                msg_out: Dict = {"execute": command}
                if arguments:
                    msg_out["arguments"] = arguments
                try:
                    f.write(json.dumps(msg_out).encode() + b"\n")
                    f.flush()
                    while True:
                        line = f.readline()
                        if not line:
                            raise QmpError("QEMU closed its control socket.")
                        msg = json.loads(line)
                        if "error" in msg:
                            raise QmpError(str((msg["error"] or {}).get("desc") or msg["error"]))
                        if "return" in msg:
                            return msg["return"]
                except (OSError, ValueError) as e:
                    raise QmpError(f"QEMU's control socket did not answer: {e}") from e

            try:
                call("qmp_capabilities")
                yield call
            finally:
                # The file holds the socket open past the `with` while a
                # `call` is still referenced, and QEMU's control socket takes
                # one client at a time: the next one would wait forever.
                f.close()
    except (OSError, ValueError) as e:
        raise QmpError(f"QEMU's control socket did not answer: {e}") from e


def qmp_execute(sock_path: Path, command: str, arguments: Optional[Dict] = None,
                timeout: float = 5.0):
    """One QMP command with its arguments; what QEMU returned, or `QmpError`
    with what it said. Events QEMU sends in between are skipped."""
    with qmp_session(sock_path, timeout) as call:
        return call(command, arguments)


# ── one person's machine ──────────────────────────────────────────────────────

class MachineSilent(WorkstationError):
    """A machine that took a request and never answered it: it went down, or is
    going down, under it. `Fleet._came_back` finds out which."""


class Machine:
    """What the fleet needs of a person's machine. `QemuMachine` is the real
    one; a test gives the fleet another, with the same five methods, so the
    forwarding is driven for real without a hypervisor."""

    account: str
    port: Optional[int]
    token: str
    #: Own images, added: the image this machine boots — its library fields
    #: (`protocol.OWN_IMAGE_FIELDS`) — or None for Pantheon's own desktop.
    own_image: Optional[Dict] = None

    def exists(self) -> bool:  # pragma: no cover - interface
        raise NotImplementedError

    def running(self) -> bool:  # pragma: no cover - interface
        raise NotImplementedError

    def start(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def stop(self, *, graceful: bool = True) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def destroy(self) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    def set_phone_room(self, mib: int, *, wait_s: float = PHONE_ROOM_WAIT_S) -> int:
        """Plug `mib` of the phone's memory into the running machine (0 takes
        it out); what the guest holds once it has taken it. A machine with no
        room for the phone holds none."""
        return 0


def mint_machine_token(path: Path) -> str:
    """This machine's own token: made once, kept 0600 beside its disk."""
    try:
        existing = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        existing = ""
    if existing:
        return existing
    token = P.TOKEN_PREFIX + secrets.token_urlsafe(P.TOKEN_ENTROPY_BYTES)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    return token


def free_port(host: str = "127.0.0.1") -> int:
    with socket.socket() as s:
        s.bind((host, 0))
        return s.getsockname()[1]


class QemuMachine(Machine):
    """A person's VM: `<state>/machines/<account>/` holds its disk (over the
    image it was made from), its token, its console and its QMP socket."""

    def __init__(self, fleet: "Fleet", account: str) -> None:
        self.fleet = fleet
        self.account = account
        self.dir = fleet.state / "machines" / account
        self.disk = self.dir / "disk.qcow2"
        self.console = self.dir / "console.log"
        self.qmp = self.dir / "qmp.sock"
        self.port: Optional[int] = None
        self.proc: Optional[subprocess.Popen] = None
        self.token = ""

    def exists(self) -> bool:
        return self.disk.exists()

    def running(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def _create(self) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        tmp = self.dir / "disk.qcow2.tmp"
        start = self.fleet.starting_disk(self.account)
        if start is not None:
            # `B1733`. The person's own starting point: a copy of the disk as
            # they saved it, on the image it was made from (kept while a
            # starting point is made from it, `_forget_unused_images`).
            shutil.copyfile(start, tmp)
            os.replace(tmp, self.disk)
            return
        image = self.fleet.current_image()
        self.fleet.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", "qcow2",
                        "-b", str(image), str(tmp)])
        os.replace(tmp, self.disk)

    def _app_disk(self) -> Path:
        """Current daemon/phone-installer code and this machine's token.

        The phone installer must upgrade with the daemon, including for VMs
        whose persistent disk was made from an older provisioning image.
        """
        root = self.dir / "app"
        shutil.rmtree(root, ignore_errors=True)
        (root / "workstation").mkdir(parents=True)
        for src in sorted(PACKAGE_DIR.glob("*.py")):
            shutil.copy2(src, root / "workstation" / src.name)
            os.chmod(root / "workstation" / src.name, 0o644)
        shutil.copy2(self.fleet.payload / "provision.sh", root / "workstation" / "provision.sh")
        os.chmod(root / "workstation" / "provision.sh", 0o644)
        fd = os.open(root / "token", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(self.token + "\n")
        if self.account == P.SHARED_MACHINE:
            # Placement: the machine several people share. It mounts the
            # projects root, and gives each person's folder to this group.
            (root / SHARED_MACHINE_FILE).write_text("1\n", encoding="utf-8")
            gid = self.fleet.shared_projects_gid()
            if gid is not None:
                (root / PROJECTS_GID_FILE).write_text(f"{gid}\n", encoding="utf-8")
        else:
            # `B1427`: which folder the machine mounts its projects share at.
            (root / PROJECTS_FOLDER_FILE).write_text(P.project_folder_of(self.account) + "\n",
                                                     encoding="utf-8")
        # The phone's room, so the guest's phone counts it before it is plugged in.
        (root / PHONE_ROOM_FILE).write_text(
            f"{self.fleet.started_phone_room(self.account)}\n", encoding="utf-8")
        iso = self.dir / "app.iso"
        make_iso(iso, APP_LABEL, root, keep_modes=True)
        shutil.rmtree(root, ignore_errors=True)
        return iso

    def start(self) -> None:
        if self.running():
            return
        if not self.exists():
            self._create()
        self.token = mint_machine_token(self.dir / "token")
        self._app_disk()  # at the path `Fleet.machine_argv` names
        self.port = free_port()
        try:
            self.qmp.unlink()
        except FileNotFoundError:
            pass  # no socket left from a previous run: nothing to clear
        self.console.write_bytes(b"")
        argv = self.fleet.machine_argv(self)
        logger.info("starting the machine for %s (%s)", self.account, self.fleet.accel)
        # QEMU's own messages to a file, not a pipe: nothing reads a pipe
        # while the machine runs, and a full one would stall it.
        with open(self.dir / "qemu.log", "wb") as log:
            self.proc = subprocess.Popen(confined(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                         stderr=log, start_new_session=True)

    def stop(self, *, graceful: bool = True) -> None:
        proc = self.proc
        if proc is None or proc.poll() is not None:
            self.proc = None
            return
        if graceful and qmp_command(self.qmp, "system_powerdown"):
            try:
                proc.wait(timeout=STOP_GRACE_S)
            except subprocess.TimeoutExpired:
                logger.warning("the machine for %s did not power off in %.0f s; stopping it",
                               self.account, STOP_GRACE_S)
        if proc.poll() is None:
            qmp_command(self.qmp, "quit")
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=10)
        self.proc = None

    def destroy(self) -> None:
        self.stop(graceful=False)
        shutil.rmtree(self.dir, ignore_errors=True)

    def set_phone_room(self, mib: int, *, wait_s: float = PHONE_ROOM_WAIT_S) -> int:
        """Ask QEMU to resize the virtio-mem device, then wait until the guest
        has plugged (or unplugged) the blocks — what it holds when that wait
        ends, which is less than asked when the guest did not take it all."""
        path = f"/machine/peripheral/{PHONE_ROOM_DEVICE}"
        want = int(mib) * 1024 * 1024
        qmp_execute(self.qmp, "qom-set", {"path": path, "property": "requested-size",
                                          "value": want})
        deadline = time.monotonic() + wait_s
        size = 0
        while True:
            size = int(qmp_execute(self.qmp, "qom-get", {"path": path, "property": "size"}) or 0)
            if size == want or time.monotonic() >= deadline:
                return size // (1024 * 1024)
            time.sleep(0.2)

    def why_not(self) -> str:
        """What the machine said before it stopped answering, for a sentence."""
        return tail(self.dir / "qemu.log", 2) or tail(self.console, 3)


class OwnImageMachine(QemuMachine):
    """A person's machine booting an image an admin gave the host (the owner,
    2026-12-10; `workstation/own_images.py`). Same folder as their own
    machine — whose disk, `disk.qcow2`, is never touched, so moving them back
    to Pantheon's desktop finds it as they left it — and, beside it, a
    throwaway disk made fresh at every start and deleted at every stop:
    a qcow2 overlay over a raw or qcow2 image, or an empty disk beside an ISO.
    Nothing inside answers the protocol, so it has no port, no token and no
    app disk; QEMU's control socket is the way in (`screen_png`,
    `send_steps`)."""

    def __init__(self, fleet: "Fleet", account: str, image: Dict) -> None:
        super().__init__(fleet, account)
        self.own_image = dict(image)
        self.scratch = self.dir / "own-image.qcow2"
        self.screen = OI.OwnImageScreen(self)

    def exists(self) -> bool:
        # Its folder: the throwaway disk is never there while it is off.
        return self.dir.is_dir()

    def _throw_away(self) -> None:
        for path in (self.scratch, self.scratch.with_name(self.scratch.name + ".tmp")):
            try:
                path.unlink()
            except FileNotFoundError:
                pass  # nothing left from the last run: nothing to throw away

    def _make_scratch(self) -> None:
        image = self.fleet.own_images.path(self.own_image["id"])
        if image is None:
            raise WorkstationError("unavailable", f"The image an admin gave your workstation, "
                                                  f"{self.own_image.get('name')}, is no longer "
                                                  "on this host. Ask an admin to choose another.")
        self._throw_away()
        tmp = self.scratch.with_name(self.scratch.name + ".tmp")
        fmt = self.own_image["format"]
        scratch = P.OWN_IMAGE_SCRATCH_GIB * 1024 ** 3
        if fmt == "iso":
            self.fleet.run(["qemu-img", "create", "-q", "-f", "qcow2", str(tmp), str(scratch)])
        else:
            # Never smaller than the image's own disk: a smaller overlay cuts
            # the end of the disk off, and its partition table with it.
            size = max(scratch, self.fleet.own_images.virtual_bytes(self.own_image["id"]))
            self.fleet.run(["qemu-img", "create", "-q", "-f", "qcow2", "-F", fmt,
                            "-b", str(image.resolve()), str(tmp), str(size)])
        os.replace(tmp, self.scratch)

    def start(self) -> None:
        if self.running():
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        self._make_scratch()
        self.port, self.token = None, ""
        try:
            self.qmp.unlink()
        except FileNotFoundError:
            pass  # no socket left from a previous run: nothing to clear
        self.console.write_bytes(b"")
        argv = self.fleet.machine_argv(self)
        logger.info("starting the machine for %s on its own image %s (%s)", self.account,
                    self.own_image["id"], self.fleet.accel)
        try:
            self.proc = self._launch(argv)
        except BaseException:
            self._throw_away()
            raise

    def _launch(self, argv: List[str]) -> subprocess.Popen:
        """QEMU, its messages to a file (`QemuMachine.start` says why)."""
        with open(self.dir / "qemu.log", "wb") as log:
            return subprocess.Popen(confined(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=log, start_new_session=True)

    def stop(self, *, graceful: bool = True) -> None:
        # Never a clean power-off: everything the machine wrote is thrown
        # away below, so a guest's shutdown would save nothing — and a live
        # ISO may sit at a "power off?" dialog for the whole grace period.
        super().stop(graceful=False)
        self._throw_away()

    def destroy(self) -> None:
        # The folder is also where the person's own machine keeps its disk.
        self.stop()

    def set_phone_room(self, mib: int, *, wait_s: float = PHONE_ROOM_WAIT_S) -> int:
        return 0  # no room for a phone: no Pantheon inside to run one

    @contextlib.contextmanager
    def qmp_session(self):
        try:
            with qmp_session(self.qmp, timeout=10.0) as call:
                yield call
        except QmpError as e:
            raise WorkstationError("unavailable", f"Your workstation machine's screen did not "
                                                  f"answer: {e}") from e

    def answering(self) -> bool:
        """QEMU's control socket answers: the machine is up (what is inside
        is the image's own business, and shows on its screen)."""
        try:
            qmp_execute(self.qmp, "query-status", timeout=2.0)
            return True
        except QmpError:
            return False

    def screen_png(self) -> Tuple[bytes, int, int]:
        with self.qmp_session() as call:
            return OI.screendump(call, self.dir / f"screen-{secrets.token_hex(4)}.png")

    def send_steps(self, steps) -> None:
        with self.qmp_session() as call:
            OI.send_steps(call, steps)


def _image_id(image: Optional[Dict]) -> Optional[str]:
    return image.get("id") if isinstance(image, dict) else None


# ── every person's machine ────────────────────────────────────────────────────

#: `B2791`. Set in the image: this service has a network namespace to itself.
OWN_NAMESPACE_ENV = "PANTHEON_WORKSTATION_VM_OWN_NETWORK"


def confined(argv: List[str]) -> List[str]:
    """`B2791`. QEMU without the one capability this service holds, so what a
    guest could do by breaking out of its machine is not lift the rules that
    keep the out-of-band network closed. A Pantheon container has `setpriv`
    (util-linux); where this service holds no such capability, nothing changes."""
    from workstation import netrules
    tool = shutil.which("setpriv")
    # env-spelling: the service's own Dockerfile sets this, and `src/env_flags.py` is not in its image.
    if os.environ.get(OWN_NAMESPACE_ENV) != "1" or not tool or not netrules.capability(netrules.CAP_NET_ADMIN):
        return argv
    return [tool, "--bounding-set=-net_admin", "--inh-caps=-net_admin", "--", *argv]


class Fleet(System):
    """The VM backend's `System`: what `health`, `config` and `account` ask
    of a system, answered from the machines' disks — and the machines
    themselves, started on demand."""

    backend = "vm"

    # Where each person's workstation is (`placement_of`). `__init__` reads
    # them from disk; these are what a fleet made without it starts from
    # (nobody placed, nobody on the shared machine). Changed by replacing,
    # never in place, so these stay empty.
    placement_default = P.DEFAULT_PLACEMENT
    _placement_people: Dict[str, str] = types.MappingProxyType({})
    _placement_made: Dict[str, str] = types.MappingProxyType({})
    _placement_lock = threading.Lock()

    def __init__(self, state: Path, *, accel: str, accel_why: str = "",
                 base_image: Path = DEFAULT_BASE_IMAGE, payload: Path = DEFAULT_PAYLOAD,
                 memory_mib: int = DEFAULT_MEMORY_MIB, cpus: int = DEFAULT_CPUS,
                 disk_gib: int = DEFAULT_DISK_GIB,
                 machine_factory: Optional[Callable[["Fleet", str], Machine]] = None,
                 own_image_factory: Optional[Callable[["Fleet", str, Dict], Machine]] = None,
                 image_options: Optional[Dict] = None, need_image: bool = True,
                 image_on_first_use: bool = False,
                 start_timeout: float = P.MACHINE_START_S - 30.0,
                 idle_stop_s: Optional[float] = DEFAULT_IDLE_STOP_MIN * 60.0,
                 max_running: Optional[int] = None,
                 max_running_auto: bool = False,
                 memory_source: str = "default", host_mib: Optional[int] = None,
                 host_cpus: Optional[int] = None,
                 clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__()
        self.state = Path(state)
        (self.state / "machines").mkdir(parents=True, exist_ok=True)
        (self.state / "images").mkdir(parents=True, exist_ok=True)
        self.accel, self.accel_why = accel, accel_why
        self.base_image, self.payload = Path(base_image), Path(payload)
        self.cpus, self.disk_gib = cpus, disk_gib
        # The admin's memory, or the operator's / automatic one (`set_memory`).
        self.memory_default, self.memory_source = int(memory_mib), memory_source
        self.host_mib = host_mib
        self.memory_choice = self._persisted_memory()
        self.memory_mib = self.memory_choice or self.memory_default
        # The processors: the admin's pool, each person's own count inside it,
        # and `PANTHEON_WORKSTATION_VM_CPUS` for whoever chose none (`set_cpus_max`).
        self.host_cpus = host_cpus
        self._cpus_lock = threading.Lock()
        self.cpus_max_choice, self._account_cpus = self._persisted_cpus()
        self.factory = machine_factory or QemuMachine
        # Own images (the owner, 2026-12-10): the admin's images and who runs
        # which, kept with the machines; and the machine such a person gets.
        self.own_images = OI.Library(self.state / "own-images")
        self.own_image_factory = own_image_factory or OwnImageMachine
        self.image_options = dict(image_options or {})
        self.start_timeout = start_timeout
        self.network = self._persisted_network()  # `B992`
        self._closed_held: Optional[List[str]] = None  # `B2791`
        self._close_again()
        # Per machine: whether it was started with `restrict=on`, and what its
        # own daemon last said it holds (`network_report`).
        self._restricted: Dict[str, bool] = {}
        self._started_memory: Dict[str, int] = {}  # what each running machine has
        self._started_cpus: Dict[str, int] = {}    # and its processors
        self._phone_room: Dict[str, int] = {}      # the phone's memory plugged in now
        self._guest_net: Dict[str, Dict] = {}
        self._guest_run: Dict[str, str] = {}       # each machine's daemon, as it last started
        self._retiring: List[threading.Thread] = []
        self.image_state = ("ready" if not need_image
                            else "waiting" if image_on_first_use else "preparing")
        self.image_why = ""
        self._image_asked = threading.Lock()
        self._image: Optional[Path] = None
        self._machines: Dict[str, Machine] = {}
        self._locks: Dict[str, threading.Lock] = collections.defaultdict(threading.Lock)
        self._registry = threading.Lock()
        self.sudo = self._persisted_sudo()
        # Placement (module docstring): the admin's default and per-person
        # choices, and where each person's workstation was first made.
        self._placement_lock = threading.Lock()
        (self.placement_default, self._placement_people,
         self._placement_made) = self._persisted_placement()
        # `B979`: when each machine was last used and how many requests are in
        # it now; the idle time and the cap (module comment above).
        self.idle_stop_s = idle_stop_s
        self.max_running = max_running
        self._max_running_auto = max_running_auto  # follows the memory (`set_memory`)
        self._clock = clock
        self._use: Dict[str, List] = {}          # account -> [requests in flight, last use]
        self._use_lock = threading.Lock()
        self._start_lock = threading.Lock()
        self._last_clock_sync = 0.0  # `B984`

    # -- the System interface ---------------------------------------------------

    def home(self, account: str) -> Path:
        # Where the home is inside that person's machine.
        return Path("/home") / account

    def accounts(self) -> List[str]:
        root = self.state / "machines"
        own = {p.name for p in root.iterdir()
               if P.ACCOUNT_RE.match(p.name) and self.machine_for(p.name).exists()}
        return sorted(own | set(self.shared_accounts()))

    def has_home(self, account: str) -> bool:
        """`B959`: a person's machine exists — looked at, nothing started.
        On the shared machine: that machine exists and their account was made
        in it."""
        if self.placement_of(account) == "shared":
            return (account in self.shared_accounts()
                    and self.machine_for(P.SHARED_MACHINE).exists())
        return self.machine_for(account).exists()

    def machine(self) -> Dict:
        return {"virtualization": "kvm" if self.accel == "kvm" else "qemu",
                "accel": self.accel, "image": self.image_state}

    def machines(self) -> Dict:
        """`B979`: `health.machines` — how many run, the most that may, and
        how long one may sit unused (None: no limit / never)."""
        return {"running": len(self.running_accounts()), "max_running": self.max_running,
                "idle_stop_s": self.idle_stop_s}

    def running_accounts(self) -> List[str]:
        with self._registry:
            return sorted(a for a, m in self._machines.items() if m.running())

    def set_sudo(self, on: bool) -> None:
        on = bool(on)
        path = self.state / "settings.json"
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"sudo": on}, f)
        os.replace(tmp, path)
        self.sudo = on
        for account, m in list(self._machines.items()):
            if account == P.SHARED_MACHINE:
                continue  # placement: sudo is off on the shared machine, always
            if m.own_image is not None:
                continue  # an image of its own: no daemon inside to tell
            if m.running():
                try:
                    self.forward(account, "config", {"sudo": on}, start=False)
                except WorkstationError as e:
                    logger.warning("could not tell %s's machine sudo is %s: %s",
                                   account, "on" if on else "off", e.message)

    # -- the memory each machine is given -------------------------------------
    #
    # The owner (2026-11-14): a setting in Settings, or memory that grows and
    # shrinks. Both, here: an admin's size (`config`'s `memory_mib`, kept in
    # `memory.json` on this volume), else `PANTHEON_WORKSTATION_VM_MEMORY_MIB`,
    # else automatic (`auto_memory_mib`) — and every machine hands the pages
    # its guest frees back to the host (`qemu_argv`'s free page reporting), so
    # a large size costs the host what is used. `-m` cannot change on a
    # running machine, so one started with another size is powered off cleanly
    # (its disk kept) and boots with this one on its next use, the way a
    # network change is (`_retire`).

    def _memory_path(self) -> Path:
        return self.state / "memory.json"  # `persisted_memory_at` reads it

    def _persisted_memory(self) -> Optional[int]:
        return self.persisted_memory_at(self.state)

    @staticmethod
    def persisted_memory_at(state: Path) -> Optional[int]:
        """The admin's size kept on this volume, or None (automatic)."""
        try:
            value = json.loads((Path(state) / "memory.json").read_text(encoding="utf-8")).get(
                "memory_mib")
        except (OSError, ValueError, AttributeError):
            return None
        if isinstance(value, int) and not isinstance(value, bool) \
                and P.VM_MEMORY_MIN_MIB <= value <= P.VM_MEMORY_MAX_MIB:
            return value
        return None

    def set_memory(self, choice: Optional[int]) -> None:
        """The admin's size in MiB, or None for automatic (validated by
        `Workstation.config`)."""
        path = self._memory_path()
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"memory_mib": choice}, f)
        os.replace(tmp, path)
        self.memory_choice = choice
        self.memory_mib = choice or self.memory_default
        if self._max_running_auto:
            self.max_running = max_running_from_env("", self.memory_mib, self.host_mib)
        for account in self.running_accounts():
            if self._out_of_date(account):
                self._retire(account)

    def memory_report(self) -> Dict:
        """`health`'s and `config`'s words for it: the size a machine starts
        with, the admin's choice (None: automatic), what automatic is here and
        where that came from (`env` or `auto`), the host's memory, and that
        free pages go back to it."""
        return {"memory_mib": self.memory_mib, "memory_choice": self.memory_choice,
                "memory_default_mib": self.memory_default,
                "memory_default_source": self.memory_source,
                "host_memory_mib": self.host_mib, "memory_returns_to_host": True,
                "phone_room_mib": self.phone_room_mib}

    # -- the processors each machine is given -----------------------------------
    #
    # The owner (2026-11-16): *"The CPU setting should be user configurable
    # with whatever is available for pantheon to use (admin set)"*. The pool is
    # the admin's (`config`'s `cpus_max`, kept in `cpus.json` on this volume),
    # every processor the host has until one is chosen, and held at the host's
    # when it is set above it. Inside it each person chooses their own
    # machine's count (`ROUTES["cpus"]`), else `PANTHEON_WORKSTATION_VM_CPUS`.
    # One machine's count is nobody else's. `-smp` cannot change on a running
    # machine, so one started with another count is powered off cleanly and
    # boots with this one on its next use, as with memory.

    def _cpus_path(self) -> Path:
        return self.state / "cpus.json"

    def _persisted_cpus(self) -> Tuple[Optional[int], Dict[str, int]]:
        try:
            data = json.loads(self._cpus_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None, {}
        if not isinstance(data, dict):
            return None, {}

        def count(v) -> bool:
            return (isinstance(v, int) and not isinstance(v, bool)
                    and P.VM_CPUS_MIN <= v <= P.VM_CPUS_MAX)

        pool = data.get("cpus_max")
        accounts = data.get("accounts") if isinstance(data.get("accounts"), dict) else {}
        return (pool if count(pool) else None,
                {a: v for a, v in accounts.items()
                 if isinstance(a, str) and P.ACCOUNT_RE.match(a) and count(v)})

    def _save_cpus(self) -> None:
        path = self._cpus_path()
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"cpus_max": self.cpus_max_choice,
                       "accounts": dict(sorted(self._account_cpus.items()))}, f)
        os.replace(tmp, path)

    @property
    def cpus_max(self) -> int:
        """The most processors any one machine may have: the admin's pool,
        held at what the host has."""
        host = self.host_cpus or P.VM_CPUS_MAX
        return min(self.cpus_max_choice or host, host)

    def account_cpus(self, account: str) -> int:
        """What this person's machine starts with. The shared machine, which
        is nobody's, starts with the whole pool."""
        if account == P.SHARED_MACHINE:
            return self.cpus_max
        return max(P.VM_CPUS_MIN,
                   min(self._account_cpus.get(account) or self.cpus, self.cpus_max))

    def set_cpus_max(self, choice: Optional[int]) -> None:
        """The admin's pool, or None for every processor the host has
        (validated by `Workstation.config`)."""
        with self._cpus_lock:
            self.cpus_max_choice = choice
            self._save_cpus()
        for account in self.running_accounts():
            if self._out_of_date(account):
                self._retire(account)

    def cpus_report(self) -> Dict:
        """`health`'s and `config`'s words for the pool."""
        return {"cpus_max": self.cpus_max, "cpus_max_choice": self.cpus_max_choice,
                "cpus_default": min(self.cpus, self.cpus_max), "host_cpus": self.host_cpus}

    def machine_cpus(self, account: str, body: Dict) -> Dict:
        """`ROUTES["cpus"]` for one person: asked, or chosen inside the pool.
        A person on the shared machine has no machine of their own to size:
        asked, it says what the shared one has; chosen, it says why not."""
        if self.placement_of(account) == "shared":
            if body.get("cpus") is not None:
                raise WorkstationError("bad_request", SHARED_CPUS_SENTENCE)
            m = self.machine_for(P.SHARED_MACHINE)
            return {"account": account, "cpus": self.cpus_max, "cpus_choice": None,
                    "cpus_default": self.cpus_max, "cpus_max": self.cpus_max,
                    "running_cpus": (self._started_cpus.get(P.SHARED_MACHINE)
                                     if m.running() else None),
                    "placement": "shared"}
        if "cpus" in body:
            count = body["cpus"]
            if count is not None and count > self.cpus_max:
                raise WorkstationError(
                    "bad_request", f"“cpus” is at most {self.cpus_max}: that is how many "
                    "processors this workstation makes available to each machine.")
            with self._cpus_lock:
                if count is None:
                    self._account_cpus.pop(account, None)
                else:
                    self._account_cpus[account] = count
                self._save_cpus()
            if self.machine_for(account).running() and self._out_of_date(account):
                self._retire(account)
        running = self._started_cpus.get(account) if self.machine_for(account).running() else None
        return {"account": account, "cpus": self.account_cpus(account),
                "cpus_choice": self._account_cpus.get(account),
                "cpus_default": min(self.cpus, self.cpus_max), "cpus_max": self.cpus_max,
                "running_cpus": running}

    # -- the phone's memory, plugged in while Android runs ---------------------

    def phone_room_for(self, memory_mib: int) -> int:
        """The room a machine of `memory_mib` is started with: the phone's
        memory under KVM (Android needs it) where the machine is too small to
        hold the phone and the host can spare it; else none."""
        if (self.accel != "kvm" or memory_mib >= PHONE_ROOM_MEMORY_MIB
                or not phone_room_fits(self.host_mib, memory_mib)):
            return 0
        return PHONE_ROOM_HOTPLUG_MIB

    @property
    def phone_room_mib(self) -> int:
        return self.phone_room_for(self.memory_mib)

    def started_phone_room(self, account: str) -> int:
        name = self.machine_name(account)
        if name == P.SHARED_MACHINE:
            return 0  # the phone is its own VM beside, never memory in a shared one
        return self.phone_room_for(self._started_memory.get(name, self.memory_mib))

    def plugged_room(self, account: str) -> int:
        return self._phone_room.get(self.machine_name(account), 0)

    def set_phone_room(self, account: str, mib: int) -> int:
        """Plug `mib` of the phone's memory into this person's running machine,
        or take it out (0); what it holds afterwards."""
        if self.machine_name(account) == P.SHARED_MACHINE:
            return 0
        m = self.machine_for(account)
        room = self.started_phone_room(account)
        if not room or not m.running():
            self._phone_room.pop(account, None)
            return 0
        mib = max(0, min(int(mib), room))
        try:
            got = m.set_phone_room(mib)
        except QmpError as e:
            logger.warning("could not resize %s's phone memory to %d MiB: %s", account, mib, e)
            got = self._phone_room.get(account, 0) if mib else 0
        self._phone_room[account] = got
        logger.info("%s's machine holds %d MiB of the phone's memory", account, got)
        return got

    def _out_of_date(self, account: str) -> bool:
        """Started with a network, a memory size or a number of processors
        that is no longer the one it should have."""
        return (self._wrong_network(account) or self._image_changed(account)
                or self._started_memory.get(account, self.memory_mib) != self.memory_mib
                or self._started_cpus.get(account, self.account_cpus(account))
                != self.account_cpus(account))

    # -- `B992`: the admin's network mode, held as far as this backend can ------
    #
    # *none* is held OUTSIDE each machine: its user-mode network is started with
    # `restrict=on`, and libslirp — QEMU's network stack, in QEMU's own process —
    # then drops every packet the machine sends out or to the host, except DHCP
    # and the one forwarded port the daemon answers on (read in libslirp's
    # `udp.c`, `udp6.c`, `tcp_input.c`, `ip_icmp.c`, `ip6_icmp.c`, 2026-10-01: a
    # new TCP connection is answered with a reset, UDP and ICMP dropped). Root in
    # the machine cannot change a netdev it has no handle on. A netdev cannot be
    # changed on a running machine, so a running machine whose network is not
    # the admin's is powered off (cleanly, its disk kept) and boots with it on
    # its next use; until then the report says the mode is still pending.
    #
    # *internet* cannot be said to user mode — it does not filter by
    # destination — so it is held INSIDE each machine: pushed to the machine's
    # daemon like `sudo`, which holds it for workstation accounts with `nft`
    # (`P20-06`'s accounts layer; the machine image has `nftables` since then).
    # That holds while `sudo` is off: an agent with `sudo` is root in its
    # machine and can delete the table — and the panel says exactly that. A
    # machine that answers without holding it (made from an older image) is
    # powered off and refused with a sentence, never run under a wider network.
    #
    # Not done: a gate in front of the VM host (`P20-06`'s, as the container
    # has). Its rules hold for the whole namespace QEMU's sockets live in, which
    # is also where this host makes the machine image on its first start, from
    # Ubuntu's and Mozilla's repositories: under *none* or *internet* the image
    # could not be made. Holding *internet* against root here needs rules
    # scoped to the machines' QEMU processes alone — filed, not built.

    def _network_path(self) -> Path:
        return self.state / "network.json"

    def _persisted_network(self) -> str:
        try:
            value = json.loads(self._network_path().read_text(encoding="utf-8")).get("network")
        except (OSError, ValueError, AttributeError):
            return "full"  # the product's default (`D-2026-09-30-03`)
        return value if value in P.NETWORK_MODES else "full"

    def set_network(self, mode: str) -> None:
        path = self._network_path()
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"network": mode}, f)
        os.replace(tmp, path)
        self.network = mode
        for account in self.running_accounts():
            own = self._runs_own(account)
            if self._restricted.get(account, False) != self._wants_restrict(account, own):
                self._retire(account)
                continue
            if own:
                continue  # an image of its own: nothing inside to tell
            try:
                self._hold(account, self.machine_for(account))
            except WorkstationError as e:
                logger.warning("%s's machine did not take network %s: %s", account, mode,
                               e.message)
                self._retire(account)

    def _hold(self, account: str, m: Machine) -> None:
        """Tell the machine's daemon the mode and keep what it says it holds;
        a machine that cannot hold *internet* is a `WorkstationError`."""
        answer = self._call(m, "config", body={"network": self.network}) or {}
        self._guest_net[account] = {k: answer.get(k) for k in
                                    ("network_in_force", "network_enforcement")}
        if self.network == "internet" and not self._holds_internet(account):
            raise WorkstationError("unavailable", INTERNET_UNHELD_SENTENCE)

    def _holds_internet(self, account: str) -> bool:
        said = self._guest_net.get(account) or {}
        return (said.get("network_enforcement") == "accounts"
                and said.get("network_in_force") == "internet")

    def _wrong_network(self, account: str) -> bool:
        own = self._runs_own(account)
        return (self._restricted.get(account, False) != self._wants_restrict(account, own)
                or (self.network == "internet" and not own
                    and not self._holds_internet(account)))

    def _retire(self, account: str) -> None:
        """Power the machine off in the background (a clean power-off takes up
        to `STOP_GRACE_S`), holding its lock so a call waits and then boots it
        with the network it should have."""
        def go() -> None:
            with self._locks[account]:
                m = self.machine_for(account)
                if m.running() and self._out_of_date(account):
                    logger.info("powering off %s's machine: it boots again with network %s, "
                                "%d MiB and %d CPUs", account, self.network, self.memory_mib,
                                self.account_cpus(account))
                    m.stop(graceful=True)
        t = threading.Thread(target=go, name=f"retire-{account}", daemon=True)
        self._retiring.append(t)
        t.start()

    def wait_retired(self, timeout: float = STOP_GRACE_S + 20) -> None:
        for t in list(self._retiring):
            t.join(timeout)
        self._retiring = [t for t in self._retiring if t.is_alive()]

    def _held(self, account: str) -> str:
        if self._restricted.get(account, False):
            return "none"
        said = self._guest_net.get(account) or {}
        if said.get("network_enforcement") == "accounts" and \
                said.get("network_in_force") in P.NETWORK_MODES:
            return said["network_in_force"]
        return "full"

    # -- `B2791`: ranges refused in every mode, for every machine --------------
    # A machine's traffic leaves as this service's own (libslirp opens it), so
    # rules in this container's namespace hold it, and root in a machine has no
    # way to them. Only in a container of its own: on a machine shared with
    # anything else the same rule would close the range to that too.

    def _hold_closed(self, closed: List[str]) -> None:
        from workstation import netrules
        self._closed_held = None
        # env-spelling: as in `confined`: set by this service's Dockerfile.
        if os.environ.get(OWN_NAMESPACE_ENV) != "1" or not netrules.capability(netrules.CAP_NET_ADMIN):
            return
        try:
            netrules.apply(netrules.closed_ruleset(closed))
            if not netrules.closed_in_force(closed):
                raise netrules.RulesError("the kernel has something else loaded")
            if closed:
                netrules.self_test()
        except netrules.RulesError as e:
            logger.error("out-of-band ranges not closed for the machines: %s", e)
            return
        self._closed_held = closed

    def set_closed(self, closed: List[str]) -> None:
        path = self.state / "closed.json"
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(closed), encoding="utf-8")
        os.replace(tmp, path)
        self.closed = closed
        self._hold_closed(closed)

    def _close_again(self) -> None:
        """What was closed is closed again before a machine starts."""
        try:
            self._hold_closed(json.loads((self.state / "closed.json").read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass    # nothing was ever closed here
        except (OSError, ValueError) as e:
            logger.error("the closed ranges kept here could not be read: %s", e)

    def closed_report(self) -> Dict:
        held = self._closed_held
        return {"closed": held, "closed_by": "host" if held is not None else "none"}

    def network_report(self) -> Dict:
        """What is in force on every machine that can reach anything: the
        widest mode any running machine holds — never more than is kept — or,
        with none running, the mode a machine starts with (it is not let run
        otherwise). `network_enforcement` names who holds the chosen mode
        (`hypervisor` for *none*, `accounts` for *internet*), or, under *full*,
        whoever still holds a narrower one. Root in a machine cannot reach
        this host's namespace, so `root_can_change_network` is false here; how
        far `accounts` holds is the panel's to say (`network_view`)."""
        held = [self._held(a) for a in self.running_accounts()] or [self.network]
        in_force = min(held, key=_NETWORK_WIDTH.__getitem__)
        by = _HOLDER[self.network if self.network != "full" else in_force]
        return {"network_in_force": in_force, "network_enforcement": by,
                "root_can_change_network": False}

    def _persisted_sudo(self) -> bool:
        try:
            value = json.loads((self.state / "settings.json").read_text(encoding="utf-8")).get("sudo")
        except (OSError, ValueError, AttributeError):
            return True  # the product's default (`D-2026-09-30-03`)
        return value if isinstance(value, bool) else True

    # -- placement: a machine of their own, or the shared one --------------------
    #
    # The owner (2026-11-17): the admin decides whether a person runs a VM of
    # their own or has an account made on a shared one, so a small host stays
    # lean and a large one gives its power users a machine each. Kept here, on
    # the host, with the machines (`placement.json`): the admin's default, the
    # people the admin placed by name, and where each person's workstation was
    # first made — so changing the default moves nobody who already has one.

    def _placement_path(self) -> Path:
        return self.state / "placement.json"

    def _persisted_placement(self) -> Tuple[str, Dict[str, str], Dict[str, str]]:
        try:
            data = json.loads(self._placement_path().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}

        def placed(raw) -> Dict[str, str]:
            if not isinstance(raw, dict):
                return {}
            return {a: w for a, w in raw.items()
                    if isinstance(a, str) and P.ACCOUNT_RE.match(a) and w in P.PLACEMENTS}
        default = data.get("default")
        return (default if default in P.PLACEMENTS else P.DEFAULT_PLACEMENT,
                placed(data.get("people")), placed(data.get("made")))

    def _save_placement(self) -> None:
        path = self._placement_path()
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"default": self.placement_default,
                       "people": dict(sorted(self._placement_people.items())),
                       "made": dict(sorted(self._placement_made.items()))}, f)
        os.replace(tmp, path)

    def placement_of(self, account: str) -> str:
        """Where this person's workstation is (`protocol.PLACEMENTS`): where
        the admin placed them by name; else where it was made; else — a
        machine of their own from before placement existed — `own`; else the
        admin's default, which is where it will be made."""
        if account == P.SHARED_MACHINE:
            return "shared"
        with self._placement_lock:
            chosen = self._placement_people.get(account) or self._placement_made.get(account)
        if chosen:
            return chosen
        if P.ACCOUNT_RE.match(account or "") and self.machine_for(account).exists():
            return "own"
        return self.placement_default

    def machine_name(self, account: str) -> str:
        """The machine this person's routes go to: theirs, or the shared one.
        A machine's own name answers itself, so every per-machine record
        (`_started_memory`, `_locks`, `_use`, …) is kept by this name."""
        return P.SHARED_MACHINE if self.placement_of(account) == "shared" else account

    def machine_of(self, account: str) -> Machine:
        return self.machine_for(self.machine_name(account))

    def shared_accounts(self) -> List[str]:
        """The people whose workstation was made on the shared machine."""
        with self._placement_lock:
            return sorted(a for a, w in self._placement_made.items() if w == "shared")

    def _note_made(self, account: str) -> None:
        """Where a person's workstation is made, kept the first time it is."""
        if not P.ACCOUNT_RE.match(account or ""):
            return
        where = self.placement_of(account)
        with self._placement_lock:
            if self._placement_made.get(account) == where:
                return
            made = dict(self._placement_made)
            made[account] = where
            self._placement_made = made
            self._save_placement()

    def set_placement(self, default: str, people: Dict[str, str]) -> None:
        """The admin's default and per-person placement (checked by
        `agentd.check_placement`). A person moved off a machine of their own
        has it powered off cleanly, its disk kept: their work goes on in the
        shared machine, and their own machine is there again if they are
        moved back. A person moved off the shared machine keeps their home in
        it the same way."""
        with self._placement_lock:
            self.placement_default = default
            self._placement_people = dict(people)
            self._save_placement()
        for name in self.running_accounts():
            if name != P.SHARED_MACHINE and self.machine_name(name) != name:
                self._power_off(name, "moved to the shared machine")

    def _power_off(self, name: str, why: str) -> None:
        def go() -> None:
            with self._locks[name]:
                m = self.machine_for(name)
                if m.running():
                    logger.info("powering off %s's machine: %s", name, why)
                    m.stop(graceful=True)
        t = threading.Thread(target=go, name=f"power-off-{name}", daemon=True)
        self._retiring.append(t)
        t.start()

    def placement_report(self) -> Dict:
        """`health`'s and `config`'s words for it (`protocol.ROUTES["config"]`)."""
        with self._placement_lock:
            default, people = self.placement_default, dict(sorted(self._placement_people.items()))
        try:
            where = {a: self.placement_of(a) for a in self.accounts()}
        except OSError:
            where = {}
        return {"placement": {"default": default, "people": people, "where": where,
                              "shared": {"running": self.machine_for(P.SHARED_MACHINE).running(),
                                         "accounts": self.shared_accounts()},
                              "shared_sudo": False}}

    def _shared_body(self) -> Dict[str, List[str]]:
        return {slug: list(accounts) for slug, accounts in sorted(self.shared_projects.items())}

    def make_shared_dirs(self) -> None:
        """`B2564`. Nothing on this host: the shared machine, which has the whole
        projects root, makes each folder and its group (`set_shared_projects`).
        A machine of one person's own has only their own folder, so a shared
        project is reached from the shared machine and not from one of those."""

    def set_shared_projects(self, projects) -> None:
        """`B2564`. Kept here for `health`, and told to the shared machine."""
        super().set_shared_projects(projects)
        m = self.machine_for(P.SHARED_MACHINE)
        if m.running():
            try:
                self._call(m, "config", body={"shared_projects": self._shared_body()})
            except WorkstationError as e:
                logger.warning("could not tell the shared machine the shared projects: %s",
                               e.message)

    def set_admins(self, accounts) -> None:
        """`B1424`, and on the shared machine too: who reaches every person's
        projects folder there (a machine of one person's own has only theirs)."""
        super().set_admins(accounts)
        m = self.machine_for(P.SHARED_MACHINE)
        if m.running():
            try:
                self._call(m, "config", body={"admins": sorted(self.admin_accounts)})
            except WorkstationError as e:
                logger.warning("could not tell the shared machine who the admins are: %s",
                               e.message)

    @staticmethod
    def shared_projects_gid() -> Optional[int]:
        """The group Pantheon runs as, which each person's projects folder on
        the shared machine is given to — the pairing group
        (`PANTHEON_WORKSTATION_PAIRING_GID`). Not `projects_gid`: that is the
        `System` attribute every daemon has, and an instance's `None` there
        hid a method of the same name."""
        from workstation.__main__ import PAIRING_GID_ENV   # the one spelling
        raw = os.environ.get(PAIRING_GID_ENV, "").strip()
        return int(raw) if raw.isdigit() and 0 < int(raw) <= 1 << 20 else None

    # -- the image --------------------------------------------------------------

    def run(self, argv: List[str]) -> None:
        done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if done.returncode != 0:
            raise WorkstationError("unavailable", f"{argv[0]} failed: "
                                   f"{done.stderr.decode('utf-8', 'replace').strip()[-300:]}")

    def current_image(self) -> Path:
        if self.image_state != "ready" or self._image is None:
            raise WorkstationError("unavailable", self.image_sentence())
        return self._image

    def image_sentence(self) -> str:
        if self.image_state == "failed":
            return ("The workstation's machine image could not be made, so no machine can start: "
                    f"{self.image_why or 'see the workstation container log'}. Restart the "
                    "workstation container to try again.")
        if self.image_state == "waiting":
            return ("The workstation has not made its machine image yet; it starts making it now. "
                    "With KVM that takes minutes; without it, much longer. Try again shortly.")
        return ("The workstation is still making the machine image every person's machine starts "
                "from — Ubuntu, the desktop, the tools and Firefox, once, on its first start. With "
                "KVM that takes minutes; without it, much longer. Try again shortly.")

    def _base_digest(self) -> str:
        """The base image's SHA-256, kept beside it so a restart need not hash
        600 MB again — keyed on size and modification time."""
        st = self.base_image.stat()
        key = f"{st.st_size}:{int(st.st_mtime)}"
        cache = self.state / "images" / "base.sha256"
        try:
            k, digest = cache.read_text().split()
            if k == key:
                return digest
        except (OSError, ValueError):
            pass  # no usable cache: the image is hashed again below
        h = hashlib.sha256()
        with open(self.base_image, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        cache.write_text(f"{key} {h.hexdigest()}\n")
        return h.hexdigest()

    def want_image(self) -> bool:
        """Start making the image if it waits for its first use (`image_when`
        `on_first_use`); True when this call started it."""
        with self._image_asked:
            if self.image_state != "waiting":
                return False
            self.image_state = "preparing"
        logger.info("the workstation was asked for: making the machine image now")
        threading.Thread(target=self.prepare_image, name="image", daemon=True).start()
        return True

    def prepare_image(self) -> None:
        """The image for this payload: found, or made (module docstring). Sets
        `image_state`; never raises."""
        try:
            digest = payload_digest(self.payload, self._base_digest())
            image = self.state / "images" / f"image-{digest[:16]}.qcow2"
            if image.exists():
                self._image, self.image_state = image, "ready"
                logger.info("machine image %s is ready", image.name)
                return
            self.image_state = "preparing"
            started = time.monotonic()
            self._make_image(image, digest)
            self._image, self.image_state = image, "ready"
            logger.info("machine image %s made in %.0f s (%s)", image.name,
                        time.monotonic() - started, self.accel)
            self._forget_unused_images(keep=image)
        except WorkstationError as e:
            self.image_state, self.image_why = "failed", e.message
            logger.error("the machine image could not be made: %s", e.message)
        except Exception as e:  # noqa: BLE001 — the reason goes to the panel, the trace to the log
            self.image_state, self.image_why = "failed", f"{type(e).__name__}: {e}"
            logger.exception("the machine image could not be made")

    def _make_image(self, image: Path, digest: str) -> None:
        work = self.state / "images" / "making"
        shutil.rmtree(work, ignore_errors=True)
        free = shutil.disk_usage(self.state).free
        if free < IMAGE_NEEDS_BYTES:
            raise WorkstationError(
                "unavailable", f"making it needs about {IMAGE_NEEDS_BYTES // 10**9} GB free where "
                               f"the workstation keeps its machines, and {free / 10**9:.1f} GB is")
        (work / "seed").mkdir(parents=True)
        disk = work / "disk.qcow2"
        self.run(["qemu-img", "convert", "-O", "qcow2", str(self.base_image), str(disk)])
        self.run(["qemu-img", "resize", "-q", str(disk), f"{int(self.disk_gib)}G"])
        opts = self.image_options
        ca = Path(opts["apt_ca"]).read_bytes() if opts.get("apt_ca") else None
        (work / "seed" / "user-data").write_text(image_user_data(
            self.payload, apt_mirror=opts.get("apt_mirror", ""),
            apt_proxy=opts.get("apt_proxy", ""), apt_ca=ca), encoding="utf-8")
        (work / "seed" / "meta-data").write_text(image_meta_data(digest), encoding="utf-8")
        seed = work / "seed.iso"
        make_iso(seed, "cidata", work / "seed", keep_modes=False)
        console = work / "console.log"
        argv = qemu_argv(name="pantheon-image", accel=self.accel, cpus=self.cpus,
                         memory_mib=max(self.memory_mib, 2048), disk=disk, iso=seed,
                         console=console, qmp=work / "qmp.sock")
        logger.info("making the machine image (%s); its console is %s", self.accel, console)
        with open(work / "qemu.log", "wb") as log:
            proc = subprocess.Popen(confined(argv), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                    stderr=log, start_new_session=True)
        try:
            proc.wait(timeout=IMAGE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
            raise WorkstationError("unavailable", f"making it took longer than "
                                                  f"{IMAGE_TIMEOUT_S / 3600:.0f} h")
        verdict = read_verdict(console)
        if verdict is not True:
            disk.unlink(missing_ok=True)  # gigabytes of a failed attempt; its console is kept
            said = tail(work / "qemu.log", 2)
            raise WorkstationError("unavailable", ("its provisioning failed" if verdict is False
                                                   else "it stopped before it said it was done")
                                   + f": {said or tail(console)}")
        shutil.copy2(console, image.with_suffix(".log"))
        # Moved, not copied: a compacting copy needs the image's size free a
        # second time, and measured `P20-07` it failed for exactly that on a
        # full disk after the 33 minutes of making it — for a copy that came
        # out no smaller (2.67 GB compacted, 2.5 GB in place).
        os.replace(disk, image)
        shutil.rmtree(work, ignore_errors=True)

    def _forget_unused_images(self, keep: Path) -> None:
        """Images no machine is made from any more. Asked of `qemu-img` rather
        than remembered, because a disk's base is written in the disk."""
        used = {keep.resolve()}
        # `B1733`: a starting point's disk is made from an image as surely as
        # a machine's is.
        disks = list((self.state / "machines").glob("*/disk.qcow2"))
        disks += list((self.state / "starting-points").glob("*/disk.qcow2"))
        for disk in disks:
            try:
                info = json.loads(subprocess.run(
                    ["qemu-img", "info", "--output=json", str(disk)], capture_output=True,
                    text=True, check=True).stdout)
            except (subprocess.CalledProcessError, ValueError, OSError):
                return  # unsure which images are used: keep them all
            backing = info.get("full-backing-filename") or info.get("backing-filename")
            if backing:
                used.add(Path(backing).resolve())
        for old in (self.state / "images").glob("image-*.qcow2"):
            if old.resolve() not in used:
                logger.info("removing machine image %s: nothing is made from it", old.name)
                old.unlink(missing_ok=True)

    # -- machines ---------------------------------------------------------------

    def machine_argv(self, m: Machine) -> List[str]:
        """The QEMU command line for a person's machine: its files under its
        own folder, its forwarded port, and `restrict=on` when the network it
        is started with is *none* (`B992`)."""
        if m.own_image is not None:
            return self.own_image_argv(m)
        folder = self.state / "machines" / m.account
        shared = m.account == P.SHARED_MACHINE
        return qemu_argv(name=f"pantheon-{m.account}", accel=self.accel,
                         cpus=self._started_cpus.get(m.account, self.account_cpus(m.account)),
                         memory_mib=self._started_memory.get(m.account, self.memory_mib),
                         disk=folder / "disk.qcow2",
                         iso=folder / "app.iso", console=folder / "console.log",
                         reboots=False, qmp=folder / "qmp.sock", forward=("127.0.0.1", int(m.port or 0)),
                         restrict=self._restricted.get(m.account, False),
                         share=self.projects_root_share() if shared
                         else self.project_share(m.account),
                         hotplug_mib=self.started_phone_room(m.account))

    def projects_root_share(self) -> Optional[Path]:
        """Placement: what the shared machine is given — the projects root
        itself, a real directory and not a link, or None without one. Its
        daemon makes each person's folder in it theirs and Pantheon's group's,
        `2770`, the root `0771` (`UbuntuSystem.make_project_dirs`), as the
        container does on the same folder."""
        root = Path(os.environ.get(P.PROJECTS_DIR_ENV, "").strip() or P.PROJECTS_DIR)
        if not root.is_dir() or root.is_symlink():
            return None
        return root.resolve()

    def project_share(self, account: str) -> Optional[Path]:
        """`B1427`. This person's own projects folder on this host, made if
        missing — or None when this host was given no projects folder (an
        overlay without the mount), and the machine starts as it always did.
        Made the way the container backend makes it (`B1424`): theirs, in
        Pantheon's group, `2770`, so Pantheon reads what they build."""
        root = Path(os.environ.get(P.PROJECTS_DIR_ENV, "").strip() or P.PROJECTS_DIR)
        if not root.is_dir():
            return None
        root = root.resolve()
        name = P.project_folder_of(account)
        folder = root / name
        root_fd = folder_fd = None
        try:
            # The parent is Pantheon's trusted host directory, never exported
            # to a guest. Refuse a linked/replaced leaf and apply permissions
            # through its descriptor, never by following a user-supplied link.
            flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
            root_fd = os.open(root, flags)
            try:
                os.mkdir(name, mode=0o2770, dir_fd=root_fd)
            except FileExistsError:
                pass  # Existing exports are expected; the no-follow open below still validates the leaf.
            folder_fd = os.open(name, flags, dir_fd=root_fd)
            opened = os.fstat(folder_fd)
            from workstation.__main__ import PAIRING_GID_ENV   # the one spelling
            gid = os.environ.get(PAIRING_GID_ENV, "").strip()
            if gid.isdigit() and int(gid) and os.geteuid() == 0:
                os.fchown(folder_fd, -1, int(gid))
            os.fchmod(folder_fd, 0o2770)
            now = os.stat(name, dir_fd=root_fd, follow_symlinks=False)
            if (not stat.S_ISDIR(now.st_mode) or (now.st_dev, now.st_ino)
                    != (opened.st_dev, opened.st_ino) or folder.resolve().parent != root):
                raise OSError(errno.ELOOP, "the export folder changed or is a symbolic link")
        except OSError as e:
            raise WorkstationError("unavailable", "Your projects folder cannot be exported safely. "
                                   "Symbolic links or replaced export folders are refused; existing "
                                   "data was preserved. Ask an admin to inspect the projects directory.") from e
        finally:
            if folder_fd is not None:
                os.close(folder_fd)
            if root_fd is not None:
                os.close(root_fd)
        return folder

    def machine_for(self, account: str) -> Machine:
        """This name's machine — Pantheon's, or, for a person an admin gave an
        image of their own, that image's. One whose image changed while it
        was off is made again as the other kind; a running one is left to
        power off first (`_out_of_date`, `set_own_images`)."""
        image = self.own_image_of(account)
        with self._registry:
            m = self._machines.get(account)
            if (m is not None and _image_id(m.own_image) != _image_id(image)
                    and not m.running()):
                m = None
            if m is None:
                m = self._machines[account] = (self.own_image_factory(self, account, image)
                                               if image else self.factory(self, account))
            return m

    def ready(self, account: str) -> Machine:
        """This person's machine, started and answering — or a sentence.
        Placement: the shared machine for a person placed on it; `account`
        may also be a machine's own name (`machine_name`)."""
        self._note_made(account)
        account = self.machine_name(account)
        shared = account == P.SHARED_MACHINE
        m = self.machine_for(account)
        self._touch(account)  # `B979`
        with self._locks[account]:
            if self.held_off(account):
                raise WorkstationError("powered_off", POWERED_OFF)
            if m.running() and (m.port is not None or m.own_image is not None):
                if not self._out_of_date(account):
                    return m
                # Started under another network mode (`B992`) or memory size,
                # or another image of its own: it boots again with this one.
                m.stop(graceful=True)
                m = self.machine_for(account)
            if m.own_image is not None:
                # Nothing of Pantheon's inside: Pantheon's image is not
                # needed, and there is no daemon to configure or wait for.
                return self._start_own(account, m)
            if (not m.exists() and self.image_state != "ready"
                    and self.starting_disk(account) is None):   # `B1733`
                sentence = self.image_sentence()
                self.want_image()
                raise WorkstationError("unavailable", sentence)
            started = time.monotonic()
            with self._start_lock:  # `B979`: counted and started as one step
                others = [a for a in self.running_accounts() if a != account]
                if self.max_running is not None and len(others) >= self.max_running:
                    raise WorkstationError("unavailable", self.cap_sentence(len(others)))
                self._restricted[account] = self.network == "none"  # `B992`
                self._started_memory[account] = self.memory_mib
                self._started_cpus[account] = self.account_cpus(account)
                self._phone_room.pop(account, None)  # every machine starts with none plugged
                self._guest_net.pop(account, None)
                m.start()
            self._wait_answering(m, started)
            logger.info("the machine for %s answered after %.1f s", account,
                        time.monotonic() - started)
            # A machine that just booted knows only what its disk remembers.
            # The shared machine: sudo off, always (placement), and who the
            # admins are, since everyone's projects folder is in it.
            # `B2564`: and every shared Code project, which is in it too.
            settings = ({"sudo": False, "admins": sorted(self.admin_accounts),
                         "shared_projects": self._shared_body()} if shared
                        else {"sudo": self.sudo})
            try:
                self._call(m, "config", body=settings)
            except WorkstationError as e:
                m.stop(graceful=False)
                raise WorkstationError("unavailable", f"Your workstation machine started but "
                                                      f"refused its settings: {e.message}")
            # …and the network mode (`B992`): held, or the machine does not run.
            try:
                self._hold(account, m)
            except WorkstationError as e:
                m.stop(graceful=True)
                raise e
            # …and only the time its RTC gave it (`B984`). Not fatal: a daemon
            # older than the route answers `not_found`, and runs as it did.
            try:
                self._sync_clock(account, m)
            except WorkstationError as e:
                logger.info("the clock of %s's machine was not set: %s", account, e.message)
            return m

    def _wait_answering(self, m: Machine, started: float) -> None:
        while time.monotonic() - started < self.start_timeout:
            if not m.running():
                raise WorkstationError("unavailable", "Your workstation machine stopped while it "
                                       f"was starting: {getattr(m, 'why_not', lambda: '')()}")
            try:
                answer = self._call(m, "health", timeout=5.0)
                if answer.get("agent") == P.AGENT_NAME and "sudo" in answer:
                    self._guest_run[m.account] = str(answer.get("run") or "")
                    return
            except WorkstationError:
                pass  # still booting: not answering yet is the normal answer here
            time.sleep(1.0)
        m.stop(graceful=False)
        raise WorkstationError("unavailable", f"Your workstation machine did not answer within "
                                              f"{self.start_timeout:.0f} s of starting.")

    # -- own images (the owner, 2026-12-10; `workstation/own_images.py`) --------

    def own_image_of(self, account: str) -> Optional[Dict]:
        """The image this person's machine boots, its fields — or None: they
        run Pantheon's desktop. The shared machine never runs one, so an image
        given to a person whose workstation is on the shared machine waits in
        the map, unused, until they have a machine of their own. Read without
        `placement_of`, which asks `machine_for`, which asks this."""
        if account == P.SHARED_MACHINE or not P.ACCOUNT_RE.match(account or ""):
            return None
        image = self.own_images.image_of(account)
        if image is None:
            return None
        with self._placement_lock:
            where = self._placement_people.get(account) or self._placement_made.get(account)
            default = self.placement_default
        if where is None and default == "shared" \
                and not (self.state / "machines" / account).is_dir():
            where = "shared"   # where `placement_of` will make them
        return None if where == "shared" else image

    def _runs_own(self, name: str) -> bool:
        m = self._machines.get(name)
        return m is not None and m.own_image is not None

    def _image_changed(self, name: str) -> bool:
        m = self._machines.get(name)
        return _image_id(m.own_image if m is not None else None) \
            != _image_id(self.own_image_of(name))

    def _wants_restrict(self, name: str, own: bool) -> bool:
        """`restrict=on` for this machine. Pantheon's machine holds *internet*
        inside it (`_hold`); an image of one's own has nothing inside to hold
        it, and user mode cannot filter by destination, so under *internet*
        it runs with no network at all — narrower than the admin's choice,
        never wider."""
        return self.network != "full" if own else self.network == "none"

    def _start_own(self, account: str, m: Machine) -> Machine:
        """Start an own image's machine (its lock held) and wait for QEMU to
        answer on its control socket."""
        started = time.monotonic()
        with self._start_lock:  # `B979`: counted and started as one step
            others = [a for a in self.running_accounts() if a != account]
            if self.max_running is not None and len(others) >= self.max_running:
                raise WorkstationError("unavailable", self.cap_sentence(len(others)))
            self._restricted[account] = self._wants_restrict(account, True)
            self._started_memory[account] = self.memory_mib
            self._started_cpus[account] = self.account_cpus(account)
            self._phone_room.pop(account, None)
            self._guest_net.pop(account, None)
            m.start()
        while time.monotonic() - started < self.start_timeout:
            if not m.running():
                why = getattr(m, 'why_not', lambda: '')()
                m.stop(graceful=False)   # and its throwaway disk with it
                raise WorkstationError("unavailable", "Your workstation machine stopped while it "
                                       f"was starting: {why}")
            if m.answering():
                logger.info("the machine for %s is up on its own image after %.1f s", account,
                            time.monotonic() - started)
                return m
            time.sleep(0.2)
        m.stop(graceful=False)
        raise WorkstationError("unavailable", f"Your workstation machine did not start within "
                                              f"{self.start_timeout:.0f} s.")

    def own_image_argv(self, m: Machine) -> List[str]:
        """QEMU's command line for an own image: the person's memory and
        processors and the admin's network, as any machine; a screen and a
        tablet; the throwaway disk, and the ISO beside it read-only. No app
        disk, no forwarded port and no projects folder: nothing inside would
        use them, and an image of anyone's choosing is not handed a folder of
        the host's. AHCI and an e1000 rather than virtio: every operating
        system has drivers for those."""
        image = m.own_image or {}
        folder = self.state / "machines" / m.account
        cdrom = self.own_images.path(image.get("id", "")) if image.get("format") == "iso" \
            else None
        return qemu_argv(name=f"pantheon-{m.account}", accel=self.accel,
                         cpus=self._started_cpus.get(m.account, self.account_cpus(m.account)),
                         memory_mib=self._started_memory.get(m.account, self.memory_mib),
                         disk=folder / "own-image.qcow2", iso=None,
                         console=folder / "console.log", qmp=folder / "qmp.sock", forward=None,
                         restrict=self._restricted.get(m.account, False), screen=True,
                         cdrom=cdrom, disk_if="ide", nic="e1000")

    def screen(self, account: str):
        """`agentd.System.screen`: an own image's screen is the host's to
        grab and drive (`OwnImageScreen`); every other is in the machine."""
        m = self.machine_of(account)
        if m.own_image is not None and getattr(m, "screen", None) is not None:
            return m.screen
        return super().screen(account)

    def ensure(self, account: str) -> Dict:
        """`agentd.System.ensure`, which `Workstation`'s own screenshot and
        input call first: the person's machine, started."""
        self.ready(account)
        return {"home": str(self.home(account)), "display": None, "created": False}

    def own_images_report(self) -> Dict:
        """`health`'s and `config`'s words (`protocol.ROUTES["own_images"]`):
        who runs which image, and how many images the library holds."""
        return {"own_images": {"people": self.own_images.people(),
                               "count": len(self.own_images.list())}}

    def set_own_images(self, people: Dict[str, str]) -> None:
        """The admin's whole map (its shape checked by `Workstation.config`;
        each id checked here). A running machine whose image changes, or that
        moves onto or off one, powers off and boots the other on its next use."""
        self.own_images.set_people(people)
        for name in self.running_accounts():
            if name != P.SHARED_MACHINE and self._image_changed(name):
                self._power_off(name, "the admin gave it another image")

    def remove_own_image(self, image: str) -> Dict:
        """`ROUTES["own_image_remove"]`: everyone running it back on Pantheon's
        desktop — a running machine powered off first, here and now — and the
        image's folder gone."""
        if not P.OWN_IMAGE_ID_RE.match(image or ""):
            raise WorkstationError("bad_request", f"“{image}” is not an image id.")
        moved = self.own_images.unassign(image)
        for name in self.running_accounts():
            m = self._machines.get(name)
            if m is not None and _image_id(m.own_image) == image:
                with self._locks[name]:
                    logger.info("powering off %s's machine: its image was removed", name)
                    m.stop(graceful=False)
        return {"removed": self.own_images.remove(image), "people": moved}

    # -- `B1733`: a starting point — the machine's whole disk -------------------

    starting_point_scope = "machine"

    def starting_points_dir(self) -> Optional[Path]:
        return self.state / "starting-points"

    def starting_home(self, account: str) -> Optional[Path]:
        return None   # the whole disk is the starting point (`starting_disk`)

    def starting_disk(self, account: str) -> Optional[Path]:
        """The saved disk a reset machine is made from, or None: the image."""
        folder = self.starting_point_of(account)
        if folder is None or read_stamp(folder) is None:
            return None
        disk = folder / "disk.qcow2"
        return disk if disk.is_file() and not disk.is_symlink() else None

    def save_starting_point(self, account: str) -> Dict:
        """This person's machine, its whole disk, as their starting point —
        everything installed in it, system-wide too. Copied with the machine
        powered off (a disk copied while it is written is not one disk), and
        the machine is left off: the next thing that uses it starts it
        (`VmStation.starting_point` does, at once). Answers whether it
        was running, as `was_running`."""
        if self.machine_name(account) != account:
            raise WorkstationError("bad_request", SHARED_NOT_OWN)
        m = self.machine_for(account)
        root = self.starting_points_dir()
        with self._locks[account]:
            if not m.exists():
                raise WorkstationError("not_found", "There is nothing to save yet: your "
                                                    "workstation machine is made the first time "
                                                    "you or your agent use it.")
            was_running = m.running()
            m.stop(graceful=True)
            root.mkdir(mode=0o700, parents=True, exist_ok=True)
            os.chmod(root, 0o700)
            work = root / f".{account}.new"
            shutil.rmtree(work, ignore_errors=True)
            work.mkdir(mode=0o700)
            try:
                shutil.copyfile(m.disk, work / "disk.qcow2")
                write_stamp(work, time.time())
                replace_folder(work, root / account)
            except OSError as e:
                shutil.rmtree(work, ignore_errors=True)
                raise WorkstationError("unavailable",
                                       f"The starting point could not be saved: {e}.")
        logger.info("saved %s's machine disk as its starting point", account)
        return {**self.starting_point(account), "was_running": was_running}

    def restart(self, account: str) -> None:
        """This person's machine powered off — cleanly, as a stop for a new
        size is (`STOP_GRACE_S`, then QEMU is told to quit) — and started
        again with its disk as it was: the way back from a desktop nobody can
        reach (the owner, 2026-11-16), short of Reset, which erases. Only this
        account's machine, under its own lock; every other person's runs on.
        What the host remembers of the running machine goes with it, as at a
        reset (`ready` forgets it as it starts the machine), and the person's
        own choices (processors, memory) are kept. Nothing else is stopped:
        anything of theirs that runs beside this machine runs on."""
        if self.machine_name(account) != account:
            raise WorkstationError("bad_request", SHARED_NOT_OWN)
        m = self.machine_for(account)
        with self._locks[account]:
            self._hold_mark(account).unlink(missing_ok=True)
            if m.running():
                logger.info("restarting %s's machine at their request", account)
                m.stop(graceful=True)
        self.ready(account)

    # -- power (`protocol.ROUTES["power"]`) ----------------------------------------

    def _hold_mark(self, account: str) -> Path:
        return self.state / "machines" / account / "powered-off"

    def held_off(self, account: str) -> bool:
        """Whether somebody turned this person's machine off, as against a
        machine that stopped for being unused, which their next call boots.
        Kept on disk, so a restarted host doesn't boot it either."""
        return account != P.SHARED_MACHINE and self._hold_mark(account).exists()

    def power_off(self, account: str) -> None:
        """This person's machine shut down cleanly, its disk kept, and left off
        until `power_on` or `restart`: a screen still open on a page asks for a
        picture every few seconds, and each would have booted it again."""
        if self.machine_name(account) != account:
            raise WorkstationError("bad_request", SHARED_NOT_OWN)
        m = self.machine_for(account)
        with self._locks[account]:
            mark = self._hold_mark(account)
            mark.parent.mkdir(parents=True, exist_ok=True)
            mark.touch()
            if m.running():
                logger.info("powering off %s's machine at their request", account)
                m.stop(graceful=True)

    def power_on(self, account: str) -> None:
        name = self.machine_name(account)
        with self._locks[name]:
            self._hold_mark(name).unlink(missing_ok=True)

    def _came_back(self, account: str, m: Machine) -> bool:
        """After a request a machine never answered: wait for it to finish going
        down, start it again, and say whether it restarted. False when its
        daemon was there all along, or never came back in the time a clean
        power-off takes."""
        name = self.machine_name(account)
        before = self._guest_run.get(name)
        deadline = time.monotonic() + STOP_GRACE_S + 30.0
        while m.running():
            if time.monotonic() >= deadline:
                return False
            try:
                answer = self._call(m, "health", timeout=5.0) or {}
                return str(answer.get("run") or "") != before
            except WorkstationError:
                time.sleep(1.0)  # going down, or coming up
        self.ready(account)
        return True

    def reset(self, account: str) -> None:
        """A fresh machine from the newest image (module docstring)."""
        if self.machine_name(account) != account:
            raise WorkstationError("bad_request", SHARED_NOT_OWN)
        m = self.machine_for(account)
        if m.own_image is not None:
            # An image of its own is fresh at every start: powered off, its
            # throwaway disk goes, and the next start makes another. The
            # person's own machine's disk is not touched.
            with self._locks[account]:
                m.stop(graceful=False)
            return
        with self._locks[account]:
            if self.image_state != "ready":
                sentence = self.image_sentence()
                self.want_image()
                raise WorkstationError("unavailable", sentence)
            m.destroy()
            with self._registry:
                self._machines.pop(account, None)
            self._restricted.pop(account, None)  # `B992`
            self._started_memory.pop(account, None)
            self._started_cpus.pop(account, None)  # the person's choice is kept
            self._phone_room.pop(account, None)
            self._guest_net.pop(account, None)

    # -- `B979`: use, idleness and the cap --------------------------------------

    def _touch(self, account: str) -> None:
        account = self.machine_name(account)
        with self._use_lock:
            self._use.setdefault(account, [0, self._clock()])[1] = self._clock()

    @contextlib.contextmanager
    def _using(self, account: str):
        """A request in this person's machine: it is not idle while one is in
        flight, and its end is a use."""
        account = self.machine_name(account)
        with self._use_lock:
            use = self._use.setdefault(account, [0, self._clock()])
            use[0] += 1
            use[1] = self._clock()
        try:
            yield
        finally:
            with self._use_lock:
                use[0] -= 1
                use[1] = self._clock()

    def _idle(self, account: str) -> bool:
        with self._use_lock:
            busy, last = self._use.get(account, [0, self._clock()])
            return (self.idle_stop_s is not None and busy == 0
                    and self._clock() - last >= self.idle_stop_s)

    def reap_idle(self) -> List[str]:
        """Power off every machine idle for `idle_stop_s`, cleanly, its disk
        kept; the accounts whose machines were stopped. One that is starting
        or being reset (its lock held) is left for the next round."""
        stopped: List[str] = []
        for account in self.running_accounts():
            if not self._idle(account):
                continue
            lock = self._locks[account]
            if not lock.acquire(blocking=False):
                continue
            try:
                m = self.machine_for(account)
                if m.running() and self._idle(account):
                    logger.info("powering off the machine for %s: unused for %s", account,
                                _minutes(self.idle_stop_s or 0))
                    m.stop(graceful=True)
                    stopped.append(account)
            finally:
                lock.release()
        return stopped

    def housekeeping(self, stop: threading.Event, *, interval: float = HOUSEKEEPING_S) -> None:
        """What the host does on its own, every `interval` until `stop`: power
        off what nobody uses (`B979`), and keep the rest on time (`B984`)."""
        while not stop.wait(interval):
            try:
                self.reap_idle()
                if time.monotonic() - self._last_clock_sync >= CLOCK_SYNC_S:
                    self._last_clock_sync = time.monotonic()
                    self.sync_clocks()
            except Exception:  # noqa: BLE001 — one bad round must not end the next ones
                logger.exception("workstation housekeeping failed")

    # -- `B984`: the time ---------------------------------------------------------

    def step_clock(self, seconds: float) -> None:
        raise WorkstationError("unavailable", "The VM host keeps the clock of the machine it "
                                              "runs on. It sets its machines' clocks, never "
                                              "its own.")

    def _sync_clock(self, account: str, m: Machine) -> Optional[float]:
        """The machine's offset from this host's clock in seconds, after
        stepping it if it was more than `CLOCK_STEP_S` out; None when the
        round trip was too slow to measure (module comment above)."""
        before = time.time()
        answer = self._call(m, "clock", body={}, timeout=10.0) or {}
        after = time.time()
        seen = answer.get("time")
        if after - before > CLOCK_MAX_RTT_S or isinstance(seen, bool) \
                or not isinstance(seen, (int, float)):
            return None
        offset = float(seen) - (before + after) / 2
        # Stepped only when it is out by more than `CLOCK_STEP_S` beyond what
        # the round trip leaves unknown: a machine on time is never stepped
        # on noise.
        if abs(offset) - (after - before) / 2 > CLOCK_STEP_S:
            self._call(m, "clock", body={"step_s": -offset}, timeout=10.0)
            logger.info("set the clock of %s's machine to this host's (it was %+.3f s out)",
                        account, offset)
        return offset

    def sync_clocks(self) -> Dict[str, Optional[float]]:
        """Every running machine to this host's time: `{account: offset}`."""
        out: Dict[str, Optional[float]] = {}
        for account in self.running_accounts():
            m = self.machine_for(account)
            if m.own_image is not None:
                out[account] = None  # its own clock: nothing inside answers `clock`
                continue
            try:
                out[account] = self._sync_clock(account, m) if m.running() else None
            except WorkstationError as e:
                out[account] = None
                logger.info("the clock of %s's machine was not read: %s", account, e.message)
        return out

    def cap_sentence(self, running: int) -> str:
        machines = "1 machine" if running == 1 else f"{running} machines"
        then = (f"A machine nobody has used for {_minutes(self.idle_stop_s)} stops on its own; "
                "try again then, or ask" if self.idle_stop_s else "Ask")
        return (f"The workstation already runs {machines}, the most this host is set to hold "
                f"({ENV['max_running']}). {then} an admin to raise the limit.")

    def stop_all(self) -> None:
        threads = [threading.Thread(target=m.stop, daemon=True)
                   for m in list(self._machines.values()) if m.running()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=STOP_GRACE_S + 20)

    # -- the wire to a machine --------------------------------------------------

    def _connection(self, m: Machine, timeout: float) -> http.client.HTTPConnection:
        return http.client.HTTPConnection("127.0.0.1", int(m.port or 0), timeout=timeout)

    def _call(self, m: Machine, name: str, account: Optional[str] = None,
              body: Optional[Dict] = None, query: Optional[Dict] = None,
              timeout: float = 60.0, allow_304: bool = False) -> Optional[Dict]:
        method, path = P.route_path(name, account)
        if query:
            path += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        conn = self._connection(m, timeout)
        try:
            payload = json.dumps(body or {}).encode() if method == "POST" else None
            headers = {"Authorization": f"Bearer {m.token}"}
            if payload is not None:
                headers["Content-Type"] = "application/json"
            conn.request(method, path, body=payload, headers=headers)
            resp = conn.getresponse()
            data = resp.read()
        except (OSError, http.client.HTTPException) as e:
            kind = WorkstationError if isinstance(e, TimeoutError) else MachineSilent
            raise kind("unavailable", f"Your workstation machine stopped answering "
                                      f"({type(e).__name__}).")
        finally:
            conn.close()
        if allow_304 and resp.status == 304:  # `B974`: the frame the caller holds
            return None
        return _answer(resp.status, data)

    def forward(self, account: str, name: str, body: Optional[Dict] = None, *,
                query: Optional[Dict] = None, timeout: float = 120.0, start: bool = True,
                allow_304: bool = False) -> Optional[Dict]:
        if not start:
            m = self.machine_of(account)
            if not m.running():
                raise WorkstationError("unavailable", "Your workstation machine is not running.")
            return self._call(m, name, account, body, query, timeout, allow_304=allow_304)
        with self._using(account):  # `B979`
            m = self.ready(account)
            try:
                return self._call(m, name, account, body, query, timeout, allow_304=allow_304)
            except MachineSilent:
                # It went down under the request: `sudo reboot` in its terminal,
                # or a restart. Looked at again once it is back; a step that
                # changes something is not done twice, and the caller is told.
                if not self._came_back(account, m):
                    raise
                if name not in LOOKS_ONLY:
                    raise WorkstationError("restarted", RESTARTED)
                m = self.ready(account)
                return self._call(m, name, account, body, query, timeout, allow_304=allow_304)

    def stream_exec(self, account: str, body: Dict, on_chunk: Callable[[str, str], None],
                    caller_gone: Optional[Callable[[], bool]], timeout: float) -> Dict:
        """`exec` with `stream: true`, relayed line by line. If the caller
        hangs up, the connection to the machine is closed, and the daemon
        there kills the command (`B965`) — the hang-up travels through."""
        with self._using(account):  # `B979`: not idle while the command runs
            m = self.ready(account)
            try:
                return self._stream_exec(account, body, on_chunk, caller_gone, timeout)
            except MachineSilent:
                if self._came_back(account, m):
                    raise WorkstationError("restarted", RESTARTED)
                raise

    def _stream_exec(self, account: str, body: Dict, on_chunk: Callable[[str, str], None],
                     caller_gone: Optional[Callable[[], bool]], timeout: float) -> Dict:
        m = self.ready(account)
        method, path = P.route_path("exec", account)
        conn = self._connection(m, timeout)
        lines: "queue.Queue[Optional[bytes]]" = queue.Queue()
        sock: Optional[socket.socket] = None
        try:
            conn.request(method, path, body=json.dumps(dict(body, stream=True)).encode(),
                         headers={"Authorization": f"Bearer {m.token}",
                                  "Content-Type": "application/json"})
            # Held here: `getresponse` hands a `Connection: close` stream to the
            # response and forgets the socket, and closing the connection
            # object then closes nothing.
            sock = conn.sock
            resp = conn.getresponse()
            if resp.status != 200:
                return _answer(resp.status, resp.read())

            def pump() -> None:
                try:
                    for raw in iter(resp.readline, b""):
                        lines.put(raw)
                except (OSError, ValueError, http.client.HTTPException):
                    # The stream ended badly; the `None` below is how the
                    # waiting side learns, and it says so in a sentence.
                    pass
                lines.put(None)

            threading.Thread(target=pump, daemon=True).start()
            while True:
                try:
                    raw = lines.get(timeout=0.5)
                except queue.Empty:
                    if caller_gone is not None and caller_gone():
                        raise ConnectionResetError("the caller went away")
                    continue
                if raw is None:
                    raise MachineSilent("unavailable", "Your workstation machine stopped "
                                                       "answering while the command ran.")
                try:
                    event = json.loads(raw)
                except ValueError:
                    continue
                if event.get("type") == "exit":
                    result = {k: v for k, v in event.items() if k != "type"}
                    if result.get("error") in P.ERRORS and "stdout" not in result:
                        raise WorkstationError(result["error"], str(result.get("message") or ""))
                    return result
                on_chunk(str(event.get("type")), str(event.get("data") or ""))
        except (OSError, http.client.HTTPException) as e:
            if isinstance(e, ConnectionError):
                raise
            raise MachineSilent("unavailable", f"Your workstation machine stopped answering "
                                               f"({type(e).__name__}).")
        finally:
            # Closing is the hang-up the machine's daemon listens for.
            if sock is not None:
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already closed by the other end
                sock.close()
            conn.close()


def _answer(status: int, data: bytes) -> Dict:
    try:
        payload = json.loads(data.decode("utf-8")) if data else {}
    except (ValueError, UnicodeDecodeError):
        payload = {}
    if status == 200 and isinstance(payload, dict):
        return payload
    code = payload.get("error") if isinstance(payload, dict) else None
    message = payload.get("message") if isinstance(payload, dict) else None
    if status == 401:
        # Pantheon's token was right (it reached here); the machine's was not.
        raise WorkstationError("unavailable", "Your workstation machine refused the token the "
                                              "workstation gave it. Reset it to make it again.")
    if code in P.ERRORS and message:
        raise WorkstationError(code, str(message))
    raise WorkstationError("internal", f"Your workstation machine answered {status}.")


# ── the protocol, answered by forwarding ──────────────────────────────────────

class VmStation(Workstation):
    """`agentd.Workstation` with each person's routes forwarded to their
    machine. `health`, `config`, `account`, the token and every byte bound are
    the base class's (module docstring)."""

    system: Fleet

    def health(self, authorised: bool) -> Dict:
        out = super().health(authorised)
        if authorised:
            out["machines"] = self.system.machines()  # `B979`
        return out

    def config(self, body: Dict) -> Dict:
        # Pantheon pushes `config` once the admin's switch is on
        # (`workstation_access.sync_config`), which is what `on_first_use`
        # waits for.
        out = super().config(body)
        self.system.want_image()
        return out

    def account(self, account: str) -> Dict:
        """`B959`: from the machine itself when it is already running (the
        exact home it has), else from its disk — and never by starting it.
        `B979`: and whether that machine is running or powered off.
        `B1684`: the `$PANTHEON_PROJECTS` its commands are given is the
        machine's own (`agentd._exec_prepare` runs there), so only a running
        machine says it; this host's would be a guess.
        Placement: and, for a person who has one, where their workstation
        is (`placement`). On
        the shared machine, their account there is asked, not made."""
        placement = self.system.placement_of(account)
        m = self.system.machine_of(account)
        own = self._own_field(account)   # own images, added
        if m.running() and m.port is not None:
            try:
                answer = dict(self.system._call(m, "account", account, timeout=10.0) or {})
                answer["machine"] = "running"
                if answer.get("exists"):
                    answer["placement"] = placement
                if own is not None:   # said only where there is one: every backend's answer has one shape
                    answer["own_image"] = own
                return answer
            except WorkstationError:
                pass  # what the disk says is still true
        answer = super().account(account)
        answer.pop("projects_env", None)
        if answer.get("exists"):
            answer["machine"] = "running" if m.running() else "stopped"
            # Where a person who has one has it; a person with none yet has
            # no placement to tell.
            answer["placement"] = placement
        if own is not None:
            answer["own_image"] = own
        return answer

    # -- own images (the owner, 2026-12-10; `workstation/own_images.py`) ------
    #
    # A person whose machine boots an admin's image has nothing of Pantheon's
    # inside it, so nothing is forwarded: this host answers their screen,
    # input and holder itself (QEMU's, through `Fleet.screen` and
    # `Workstation`'s own code), and every route that needs software inside
    # answers `unavailable` with the protocol's sentence naming the image.

    def _own(self, account: str) -> Optional[Dict]:
        return self.system.own_image_of(account) if isinstance(self.system, Fleet) else None

    def _own_field(self, account: str) -> Optional[Dict]:
        own = self._own(account)
        return None if own is None else {k: own.get(k) for k in ("id", "name", "format")}

    def _only_screen(self, account: str) -> None:
        """`unavailable`, said, for a route an own image cannot answer."""
        own = self._own(account)
        if own is not None:
            raise WorkstationError("unavailable",
                                   P.OWN_IMAGE_ONLY_SCREEN.format(name=own.get("name")))

    def own_images(self) -> Dict:
        return self.system.own_images.report()

    def own_image_add(self, reader, length: int, name: str, sha256: Optional[str]) -> Dict:
        return {"image": self.system.own_images.add_stream(reader, length, name, sha256)}

    def own_image_remove(self, image: str) -> Dict:
        return self.system.remove_own_image(image)

    def _input_size(self, account: str) -> Optional[Tuple[int, int]]:
        if self._own(account) is None:
            return None
        return self.system.screen(account).size()

    def _shared(self, account: str) -> bool:
        return isinstance(self.system, Fleet) and self.system.placement_of(account) == "shared"

    def ensure(self, account: str) -> Dict:
        if self._own(account) is not None:
            with self.system._using(account):
                self.system.ready(account)
                screen = self.system.screen(account)
                return {"account": account, "home": str(self.system.home(account)),
                        "display": None, "created": False, "sudo": False,
                        "screen": [screen.width, screen.height],
                        "holder": self.holder(account)["holder"], "projects": None,
                        "own_image": self._own_field(account)}
        return self.system.forward(account, "ensure", {}, timeout=120.0)

    def reset(self, account: str) -> Dict:
        if self._own(account) is not None:
            # Fresh at every start already: powered off and on, a new
            # throwaway disk, and the screen back with the agent.
            with self._lock:
                self._holders.pop(account, None)
                self._frames.pop(account, None)
            self.system.reset(account)
            self.ensure(account)
            return {"account": account, "reset": True}
        if self._shared(account):
            # Their home on the shared machine, back to its start — by that
            # machine's daemon, as the container resets one. Nobody else's.
            self.system.forward(account, "reset", {}, timeout=120.0)
            self.system.forward(account, "ensure", {}, timeout=120.0)
            return {"account": account, "reset": True}
        self.system.reset(account)
        # The protocol says a reset ends on a fresh desktop (`ROUTES["reset"]`).
        self.system.forward(account, "ensure", {}, timeout=120.0)
        return {"account": account, "reset": True}

    def restart(self, account: str) -> Dict:
        """`ROUTES["restart"]`: this person's machine powered off cleanly and
        started again (`Fleet.restart`), and their desktop up on it. On the
        shared machine, which others are working in: their desktop only."""
        if self._shared(account):
            return self.system.forward(account, "restart", {}, timeout=120.0)
        if self._own(account) is not None:
            with self._lock:
                self._frames.pop(account, None)  # the next picture is a new one
            self.system.restart(account)
            return {"account": account, "restarted": "machine"}
        self.system.restart(account)
        self.system.forward(account, "ensure", {}, timeout=120.0)
        return {"account": account, "restarted": "machine"}

    def power(self, account: str, body: Dict) -> Dict:
        """`ROUTES["power"]`. A machine of the person's own has a real switch.
        On the shared machine it is their desktop alone, by that machine's
        daemon; nobody else's work there is touched."""
        action, by = self._power_ask(body)
        if self._shared(account):
            if action == "status" and not self.system.machine_of(account).running():
                return {**self.power_status(account), "acted": None}
            return self.system.forward(account, "power", body, timeout=120.0)
        if action in ("off", "restart"):
            if self._own(account) is not None and by == "agent":
                raise WorkstationError("forbidden", FRESH_AT_EVERY_START)
            if self.system.machine_of(account).running():
                self._power_clear(account, by)
            with self._lock:
                self._frames.pop(account, None)
        if action == "off":
            self.system.power_off(account)
        elif action == "restart":
            self.restart(account)
        elif action == "on":
            self.system.power_on(account)
            self.ensure(account)
        return {**self.power_status(account), "acted": None if action == "status" else action}

    def power_status(self, account: str) -> Dict:
        """Whether the machine is up, read here and never by starting it; what
        is going on inside is its own daemon's answer."""
        m = self.system.machine_of(account)
        shared = self._shared(account)
        inside: Dict = {}
        if m.running() and self._own(account) is None and m.port is not None:
            try:
                inside = self.system._call(m, "power", account, {"action": "status"}, timeout=15.0) or {}
            except WorkstationError:
                pass  # going down, or a daemon from before the route
        out = {"account": account, "state": "on" if m.running() else "off",
               "scope": "desktop" if shared else "machine",
               "held": not shared and self.system.held_off(account),
               "working": int(inside.get("working") or 0),
               "windows": list(inside.get("windows") or ())[:P.MAX_POWER_WINDOWS],
               "procs": int(inside.get("procs") or 0),
               "holder": inside.get("holder") or self.holder(account)["holder"]}
        if self._own(account) is not None:
            out["fresh"] = True   # a start of it is a new one: nothing in it is kept
        return out

    def starting_point(self, account: str, body: Dict) -> Dict:
        """`B1733`. Kept here, on the host, with the disks — never asked of
        the machine. A machine powered off to be saved is started again.
        On the shared machine it is their home, kept by that machine's daemon
        beside the homes, as the container keeps one (scope `home`)."""
        self._only_screen(account)
        if self._shared(account):
            return self.system.forward(account, "starting_point", body, timeout=300.0)
        answer = super().starting_point(account, body)
        if answer.pop("was_running", False):
            self.system.forward(account, "ensure", {}, timeout=120.0)
        return answer

    def control(self, account: str, body: Dict) -> Dict:
        if self._own(account) is not None:
            # Held here, where its screen and input are answered.
            return super().control(account, body)
        return self.system.forward(account, "control", body)

    def _exec_prepare(self, account: str, body: Dict):
        # Started (and its errors said) before `200` goes out on a stream.
        self._only_screen(account)
        self.system.ready(account)
        return ("vm", dict(body))

    def exec(self, account: str, body: Dict, on_chunk=None, prepared=None,
             caller_gone=None) -> Dict:
        try:
            timeout = float(body.get("timeout_s") or P.DEFAULT_EXEC_TIMEOUT_S)
        except (TypeError, ValueError):
            timeout = P.DEFAULT_EXEC_TIMEOUT_S
        wait = min(max(timeout, 1.0), P.MAX_EXEC_TIMEOUT_S) + 60.0
        self._only_screen(account)
        if on_chunk is None:
            return self.system.forward(account, "exec", {k: v for k, v in body.items()
                                                         if k != "stream"}, timeout=wait)
        return self.system.stream_exec(account, body, on_chunk, caller_gone, wait)

    def read(self, account: str, body: Dict) -> Dict:
        self._only_screen(account)
        return self.system.forward(account, "read", body)

    def write(self, account: str, body: Dict) -> Dict:
        self._only_screen(account)
        return self.system.forward(account, "write", body)

    def list(self, account: str, body: Dict) -> Dict:
        self._only_screen(account)
        return self.system.forward(account, "list", body)

    # `code-ide` P1: the terminals, language servers and watches live in the
    # person's own machine, where their files are; each is a plain request.
    def _code(self, name: str, account: str, body: Dict) -> Dict:
        self._only_screen(account)
        try:
            wait = float(body.get("wait_ms") or 0) / 1000
        except (TypeError, ValueError):
            wait = 0.0
        timeout = 120.0 + min(max(wait, 0.0), P.PROC_MAX_WAIT_MS / 1000)
        if name == "search":
            timeout = P.SEARCH_TIMEOUT_S + 60.0
        return self.system.forward(account, name, body, timeout=timeout)

    def proc_open(self, account: str, body: Dict) -> Dict:
        return self._code("proc_open", account, body)

    def proc_read(self, account: str, body: Dict) -> Dict:
        return self._code("proc_read", account, body)

    def proc_write(self, account: str, body: Dict) -> Dict:
        return self._code("proc_write", account, body)

    def proc_resize(self, account: str, body: Dict) -> Dict:
        return self._code("proc_resize", account, body)

    def proc_close(self, account: str, body: Dict) -> Dict:
        return self._code("proc_close", account, body)

    def proc_list(self, account: str, body: Dict) -> Dict:
        return self._code("proc_list", account, body)

    def search(self, account: str, body: Dict) -> Dict:
        return self._code("search", account, body)

    def watch(self, account: str, body: Dict) -> Dict:
        return self._code("watch", account, body)

    def screenshot(self, account: str, fmt: str = "png") -> Dict:
        if self._own(account) is not None:
            # QEMU's picture of the display, in `Workstation`'s own answer
            # (always a PNG: its "mime" says so when a JPEG was asked for).
            with self.system._using(account):
                return super().screenshot(account, fmt)
        return self.system.forward(account, "screenshot", query={"format": fmt})

    def screenshot_unless(self, account: str, fmt: str, if_none_match: str = "") -> Optional[Dict]:
        """`B974`: the conditional travels to the machine, whose display can
        tell whether it moved without a grab; its `304` comes back as None.
        An own image's is answered here: grabbed, and its digest compared."""
        if self._own(account) is not None:
            return super().screenshot_unless(account, fmt, if_none_match)
        return self.system.forward(account, "screenshot", allow_304=True,
                                   query={"format": fmt, "if_none_match": if_none_match or None})

    def marks(self, account: str) -> Dict:
        """`G2`: the tree is the machine's desktop's; read there, as the account."""
        self._only_screen(account)   # the caller reads the picture instead
        return self.system.forward(account, "marks", timeout=30.0)

    def input(self, account: str, body: Dict) -> Dict:
        if self._own(account) is not None:
            # The holder rules and the bounds are `Workstation`'s; the
            # pixels are the picture's own size (`_input_size`).
            with self.system._using(account):
                self.system.ready(account)
                return super().input(account, body)
        return self.system.forward(account, "input", body,
                                   timeout=P.MAX_WAIT_MS / 1000 + 120.0)

    def browser(self, account: str, body: Dict) -> Optional[Dict]:
        """`P25-05`: the browser is the machine's; its `304` comes back as None."""
        self._only_screen(account)
        return self.system.forward(account, "browser", body, timeout=180.0, allow_304=True)

    def names(self, account: str, body: Dict) -> Dict:
        """`P27-04`: the names proxy runs in the machine, as the account."""
        self._only_screen(account)
        return self.system.forward(account, "names", body, timeout=60.0)

    def network(self, account: str, body: Dict) -> Dict:
        """`P16-20`: the check runs in the machine, on the machine's network."""
        self._only_screen(account)
        return self.system.forward(account, "network", body, timeout=30.0)

    def desktop(self, account: str) -> Dict:
        """`D-2026-10-31-01`: the machine's own answer — its display is the one
        that streams, under its own KasmVNC. An own image has no stream: it
        shows as pictures, and says so."""
        if self._own(account) is not None:
            return {"kind": None, "holder": self.holder(account)["holder"],
                    "available": False, "why": P.OWN_IMAGE_SCREEN_WHY}
        return self.system.forward(account, "desktop", timeout=120.0)

    #: What may start Android: the phone's memory is plugged in first.
    PHONE_STARTS = ("start", "install", "edition", "device")
    TOO_LITTLE_ROOM = ("Your workstation machine did not take the memory Android needs "
                       "({got} of {want} MiB). Turn Android on again; if it says this again, "
                       "restart your workstation machine.")

    def phone(self, account: str, body: Dict) -> Dict:
        """`_phone`, with the phone's memory plugged in before anything that
        may start Android and taken out again once Android is off — after a
        stop, after a start that failed, or when a status finds it off
        (the guest stops an idle phone on its own)."""
        self._only_screen(account)
        fleet = self.system
        if not isinstance(fleet, Fleet):
            return self._phone(account, body)
        action = body.get("action")
        starts = (action in self.PHONE_STARTS
                  or (action == "button" and body.get("button") == "power"))
        room = fleet.started_phone_room(account) if fleet.machine_of(account).running() else 0
        grew = False
        if starts and room and fleet.plugged_room(account) < room:
            got = fleet.set_phone_room(account, room)
            grew = True
            if got < room:
                fleet.set_phone_room(account, 0)
                raise WorkstationError("unavailable",
                                       self.TOO_LITTLE_ROOM.format(got=got, want=room))
        try:
            out = self._phone(account, body)
        except Exception:
            if grew:
                fleet.set_phone_room(account, 0)
            raise
        if (room and isinstance(out, dict) and out.get("state") in ("off", "unavailable")
                and (grew or action == "stop" or fleet.plugged_room(account))):
            fleet.set_phone_room(account, 0)
        return out

    def _phone(self, account: str, body: Dict) -> Dict:
        """The phone belongs inside its person's machine. The guest probes
        its own KVM and installed SDK; the host must not infer that nested
        Android acceleration works from its own KVM, or substitute a phone
        on this shared host when it does not."""
        action = body.get("action")
        if action == "status":
            if not self.system.machine_of(account).running():
                # The selected profile/image and SDK state live in the guest
                # disk. Do not invent them or boot/provision a VM to look.
                out = {"ok": True, "action": "status", "state": "off", "mode": None,
                       "available": False, "capability": "unknown", "can_start": True,
                       "machine": "stopped", "isolation": "per_user_vm",
                       "why": "Your VM is off. Power on to check Android prerequisites inside it."}
            else:
                out = self.system.forward(account, "phone", body, timeout=120.0, start=False)
                if self.system.accel == "kvm" and out.get("state") in ("installing", "starting"):
                    # A person watching an asynchronous SDK install/boot is
                    # using the VM even before its live stream can connect.
                    self.system._touch(account)
            return self._phone_host_capability(out)
        if action == "stop" and not self.system.machine_of(account).running():
            return {"ok": True, "action": "stop", "state": "off", "mode": None,
                    "machine": "stopped", "isolation": "per_user_vm"}
        if self.system.accel != "kvm" and action not in ("preview", "stop"):
            # TCG's virtual CPU can advertise virtualization and even give its
            # guest a /dev/kvm node. That is not hardware acceleration: the
            # Android workload is still CPU-emulated by the outer hypervisor.
            # Navigation remains available for an explicitly opened web preview.
            if (action in ("start", "install", "edition", "transfer", "app")
                    or not self._phone_is_preview(account)):
                raise WorkstationError("unavailable", self._phone_host_why())
            if action == "button" and body.get("button") == "power":
                # Never let a concurrent preview stop turn Power into Android
                # start in the guest. Its browser-preview meaning is just Off.
                body = {**body, "action": "stop"}
            elif action == "device":
                # Likewise, profile changes on this producer stay previews even
                # if another request closes the old preview between the calls.
                body = {**body, "action": "preview"}
        return self.system.forward(account, "phone", body, timeout=200.0 if action == "app" else 120.0)

    def _phone_host_why(self) -> str:
        detail = str(getattr(self.system, "accel_why", "") or "").strip()
        return ("Android requires KVM on the workstation VM host and inside your VM. "
                "This host runs user VMs with TCG CPU emulation; a guest /dev/kvm node "
                "does not make Android hardware-accelerated. Enable host KVM, then check "
                "nested KVM inside your VM. " + detail)[:1000].strip()

    def _phone_host_capability(self, out: Dict) -> Dict:
        if self.system.accel == "kvm" or out.get("mode") == "mobile_view":
            return out
        return {**out, "state": "unavailable", "mode": None, "available": False,
                "capability": "unavailable", "can_start": False, "stream_ready": False,
                "isolation": "per_user_vm", "why": self._phone_host_why()}

    def _phone_is_preview(self, account: str) -> bool:
        if not self.system.machine_of(account).running():
            return False
        out = self.system.forward(account, "phone", {"action": "status"},
                                  timeout=120.0, start=False)
        return out.get("mode") == "mobile_view"

    def phone_screen(self, account: str) -> Dict:
        self._only_screen(account)
        if not self.system.machine_of(account).running():
            return {"kind": None, "holder": self.holder(account)["holder"],
                    "why": "Your VM is off; the phone has no live screen."}
        if self.system.accel != "kvm" and not self._phone_is_preview(account):
            return {"kind": None, "holder": self.holder(account)["holder"],
                    "why": self._phone_host_why()}
        return self.system.forward(account, "phone_screen", timeout=120.0, start=False)

    def phone_screen_upstream(self, account: str, viewer: str):
        self._only_screen(account)
        if self.system.accel != "kvm" and not self._phone_is_preview(account):
            raise WorkstationError("unavailable", self._phone_host_why())
        return self._machine_stream(account, viewer, "phone_screen", start=False)

    def browser_screen(self, account: str) -> Dict:
        """`D-2026-11-01-01`: the machine's own answer — its browser runs there,
        on a screen of its own under the machine's KasmVNC."""
        self._only_screen(account)
        return self.system.forward(account, "browser_screen", timeout=120.0)

    def desktop_upstream(self, account: str, viewer: str):
        if self._own(account) is not None:
            raise WorkstationError("unavailable", P.OWN_IMAGE_SCREEN_WHY)
        return self._machine_stream(account, viewer, "desktop")

    def browser_screen_upstream(self, account: str, viewer: str):
        """`D-2026-11-01-01`: the browser's screen, from the machine, the
        desktop's way."""
        self._only_screen(account)
        return self._machine_stream(account, viewer, "browser_screen")

    @contextlib.contextmanager
    def _machine_stream(self, account: str, viewer: str, route: str, *, start: bool = True):
        """`D-2026-10-31-01`: the stream is the machine's. The upgrade goes to
        the daemon there, over the forwarded port with the machine's token, and
        that daemon goes on to its display; the `101` comes back through both.
        While the stream is open the machine is in use, so a person watching is
        never powered off for being idle (`B979`). `route` is the desktop's,
        browser screen's or phone screen's. Only the authenticated daemon
        port is forwarded; Android's adb and console stay in the guest."""
        if viewer not in P.DESKTOP_VIEWERS:
            raise WorkstationError("bad_request",
                                   f"“viewer” is one of {', '.join(P.DESKTOP_VIEWERS)}.")
        with self.system._using(account):
            m = self.system.ready(account) if start else self.system.machine_of(account)
            if not m.running() or m.port is None:
                raise WorkstationError("unavailable", "Your VM is off; the phone has no live screen.")
            _, path = P.route_path(route, account)
            try:
                sock = socket.create_connection(("127.0.0.1", int(m.port or 0)), timeout=10.0)
            except OSError as e:
                raise WorkstationError("unavailable", f"Your workstation machine stopped "
                                                      f"answering ({type(e).__name__}).")
            try:
                yield sock, f"{path}?{urlencode({'viewer': viewer})}", f"Bearer {m.token}"
            finally:
                try:
                    sock.close()
                except OSError:
                    pass  # The stream has ended; a failed close cannot restore its dead transport.


# ── the command line ──────────────────────────────────────────────────────────

def _int_env(name: str, default: int, lo: int, hi: int) -> int:
    raw = (os.environ.get(name) or "").strip()
    if not raw:
        return default
    if not raw.isdigit() or not lo <= int(raw) <= hi:
        raise SystemExit(f"{name} is a whole number from {lo} to {hi}.")
    return int(raw)


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="python3 -m workstation.vm",
                                 description="The workstation's VM backend: a machine per "
                                             f"person, protocol v{P.PROTOCOL_VERSION}.")
    ap.add_argument("--bind", default="0.0.0.0")
    ap.add_argument("--port", type=int, default=P.DEFAULT_PORT)
    ap.add_argument("--state", default=str(DEFAULT_STATE),
                    help="where the image and every machine's disk are kept (a volume)")
    ap.add_argument("--base-image", default=str(DEFAULT_BASE_IMAGE))
    ap.add_argument("--payload", default=str(DEFAULT_PAYLOAD))
    ap.add_argument("--pairing-dir", default=os.environ.get(P.PAIRING_DIR_ENV)
                    or P.DEFAULT_PAIRING_DIR)
    ap.add_argument("--log-level", default="INFO", choices=("DEBUG", "INFO", "WARNING", "ERROR"))
    return ap


HOST_LOCK = ".host.lock"


def hold_state(state: Path):
    """An exclusive lock on the state folder for this host's whole life, or
    None when another host holds it. Two hosts on one volume — the VM overlay
    left running beside the stack's own `workstation-vm` — would start the same
    person's machine twice on one disk. A lock on the volume itself holds across
    containers, which share the kernel."""
    import fcntl
    state.mkdir(parents=True, exist_ok=True)
    f = open(state / HOST_LOCK, "a+")
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        f.close()
        return None
    return f


def main(argv: Optional[List[str]] = None) -> int:
    from workstation.__main__ import PAIRING_GID_ENV, _gid, secure_pairing

    args = parser().parse_args(argv)
    logging.basicConfig(stream=sys.stdout, level=getattr(logging, args.log_level),
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # Empty (the stack's default since the Settings control): automatic.
    host_mib = host_memory_mib()
    memory = _int_env(ENV["memory"], 0, P.VM_MEMORY_MIN_MIB, P.VM_MEMORY_MAX_MIB)
    memory_source = "env" if memory else "auto"
    cpus = _int_env(ENV["cpus"], DEFAULT_CPUS, 1, 64)
    disk = _int_env(ENV["disk"], DEFAULT_DISK_GIB, 8, 4096)
    idle = idle_stop_from_env(os.environ.get(ENV["idle"], ""))  # `B979`
    cap_raw = os.environ.get(ENV["max_running"], "")
    persisted = Fleet.persisted_memory_at(Path(args.state))
    image_when = (os.environ.get(ENV["image_when"]) or "at_start").strip().lower()
    if image_when not in ("at_start", "on_first_use"):
        logger.error("%s is at_start or on_first_use.", ENV["image_when"])
        return 2
    want = (os.environ.get(ENV["accel"]) or "auto").strip().lower()
    if want not in ("auto", "kvm", "tcg"):
        logger.error("%s is auto, kvm or tcg.", ENV["accel"])
        return 2
    lock = hold_state(Path(args.state))
    if lock is None:
        logger.error("another workstation VM host is using %s (an old docker/workstation-vm.yml "
                     "container?). Stop it — `docker compose up -d --remove-orphans` — and this "
                     "one starts.", args.state)
        return 3
    try:
        gid = _gid(os.environ.get(PAIRING_GID_ENV, ""))
        accel, why = choose_accel(want=want)
        # Automatic is the plain desktop where the phone's memory is plugged
        # in while Android runs (KVM, and a host with room for it).
        memory = memory or auto_memory_mib(
            host_mib, phone_room=accel == "kvm" and phone_room_fits(host_mib, DEFAULT_MEMORY_MIB))
        cap = max_running_from_env(cap_raw, persisted or memory, host_mib)
        pairing = Path(args.pairing_dir)
        token = load_or_create_token(pairing)
        if not (os.environ.get(P.TOKEN_ENV) or "").strip():
            secure_pairing(pairing, gid)
        options = {k: (os.environ.get(ENV[k]) or "").strip()
                   for k in ("apt_mirror", "apt_proxy", "apt_ca")}
        fleet = Fleet(Path(args.state), accel=accel, accel_why=why,
                      base_image=Path(args.base_image), payload=Path(args.payload),
                      memory_mib=memory, cpus=cpus, disk_gib=disk, image_options=options,
                      idle_stop_s=idle, max_running=cap,
                      max_running_auto=cap_raw.strip().lower() in ("", "auto"),
                      memory_source=memory_source, host_mib=host_mib,
                      host_cpus=host_cpus(),
                      image_on_first_use=image_when == "on_first_use")
    except (WorkstationError, argparse.ArgumentTypeError) as e:
        logger.error("%s", getattr(e, "message", None) or e)
        return 2
    logger.info("%s", why)
    station = VmStation(fleet, token)
    server = make_server(fleet, token, bind=args.bind, port=args.port, station=station)
    if image_when == "at_start":
        threading.Thread(target=fleet.prepare_image, name="image", daemon=True).start()
    else:
        logger.info("the machine image is made when the workstation is first asked for (%s)",
                    ENV["image_when"])
    done = threading.Event()
    threading.Thread(target=fleet.housekeeping, args=(done,), name="housekeeping",
                     daemon=True).start()  # `B979`
    host, port = server.server_address[:2]
    logger.info("workstation VM backend listening on %s:%s — %s, %d MiB (%s) and %d CPUs a "
                "machine unless its person chose otherwise (at most %d), free pages returned "
                "to the host, protocol v%s", host, port, accel, fleet.memory_mib,
                "chosen in Settings" if fleet.memory_choice else memory_source,
                min(cpus, fleet.cpus_max), fleet.cpus_max, P.PROTOCOL_VERSION)
    logger.info("%s; %s", f"a machine unused for {_minutes(idle)} is powered off" if idle
                else "machines are never powered off for being unused",
                f"at most {cap} run at once" if cap is not None else "any number may run")

    def stop(signum, _frame):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, stop)
    try:
        server.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        logger.info("stopping: powering off every machine")
    finally:
        done.set()
        server.server_close()
        fleet.stop_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


__all__ = ["CLOCK_MAX_RTT_S", "CLOCK_STEP_S", "CLOCK_SYNC_S",  # `B984`
           "DEFAULT_IDLE_STOP_MIN", "MEMORY_RESERVE_MIB", "host_cpus", "host_memory_mib",  # `B979`
           "idle_stop_from_env", "max_running_from_env", "HOST_LOCK", "hold_state",
           "Fleet", "Machine", "QemuMachine", "VmStation", "choose_accel", "guest_unit",
           "image_meta_data", "image_user_data", "make_iso", "payload_digest", "payload_files",
           "qemu_argv", "read_verdict"]
