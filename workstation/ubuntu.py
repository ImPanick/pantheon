# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Ubuntu workstation's system — `P20-01`, `D-2026-09-30-03`.

`agentd.py` answers the protocol; this is how its `System` and `Screen` work on
the Ubuntu image (`workstation/Dockerfile`): **one Unix account and one X
display per person**, `sudo` as a switch, and a home that survives the
container. Standard library only and nothing from Pantheon, like the rest of
the package — a test enforces both.

ACCOUNTS
========

`account_name(owner)` (the protocol's) is the Unix name. The uid is the hard
part: homes live in a volume and `/etc/passwd` does not, so after a container
restart the files in `/home/pw-ann-…` are owned by a *number* that no longer
has a name. The account is made again on the next `ensure`, and it must get the
same number or the person's own files are somebody else's.

**The number comes from a registry kept inside the homes volume**
(`<homes>/.pantheon-workstation/accounts.json`, root 0600), not from a hash of
the name. A hash is stable, but 40,000 uids reach a 1% chance of two people
colliding at 29 people, and a collision needs a registry to settle anyway — at
which point the hash is a second source of truth beside it (`Law 7`). The
registry is the one; allocation is the lowest free uid in `UID_MIN..UID_MAX`
that is not in the file, not in `/etc/passwd` or `/etc/group`, and not
reserved (the pairing group, below). If the file is lost or unreadable it is
rebuilt from the owners of the homes themselves, which record the same fact,
before anything is allocated — a lost registry must never renumber a person.

An entry is believed only if its name is an account name and its uid is inside
the range. With `sudo` on an agent is root and can edit the file; the range
check is what stops such an edit from surviving a later `sudo` off as uid 0.

THE HOME, AND THE DAEMON THAT IS ROOT
=====================================

The daemon runs as root (it makes accounts). Every file operation it performs
for an account — `read`, `write`, `list`, the script `exec` runs — is done
**with that account's filesystem identity** (`acting_as`: `setfsuid`/`setfsgid`
on the request's own thread, supplementary groups dropped at start). The jail
in `agentd.resolve` checks a path once; a root daemon writing to that path a
moment later can be walked out of the home by an agent swapping a directory
for a symlink in between, and `chown`ing what it wrote would then hand the
agent any file on the system. Acting as the account makes the race worthless:
the kernel checks each open as the account, so the worst a swap achieves is
what the account could do anyway. With `sudo` on, operations run as root —
the agent is root-equivalent then, and the jail is lifted by the protocol.

THE DISPLAY
===========

The X server runs **as the account**, with `-displayfd` (the server picks a
free number, so an account squatting another's number only moves it along) and
an MIT cookie in the account's own `~/.Xauthority` (0600) — measured 2026-09-30
in the image: a second account without the cookie is refused (*Authorization
required*).

**The server is KasmVNC's `Xkasmvnc` where the machine has it**
(`D-2026-10-31-01`, `provision.sh` installs it), and `Xvfb` where it does not.
Both are the same X server to everything on the display — `xdotool`, `scrot`,
the damage watch — so the agent's tools do not change. What KasmVNC adds is a
websocket that streams the display as it moves, which is how a person watches
and takes over (`ROUTES["desktop"]`). It listens on 127.0.0.1 only, at a port
chosen per display, behind HTTP Basic logins only the daemon knows:

  * two logins per display, `person` and `watch` (`DESKTOP_VIEWERS`), each with
    a random secret made when the display starts and held only in the
    daemon's memory. The file KasmVNC checks them against
    (`-KasmPasswordFile`) holds their `crypt(3)` SHA-256 hashes, and is root's:
    `<desktop root>/<uid>/kasmpasswd`, 0640 to the account's group, in a 0750
    directory, so the account's own programs can read it (the server is one
    of them) and none can change it. Another account on the machine reaches
    the port and has no secret to give it;
  * who may drive is in that file too: `watch` is `r` always, and `person` is
    `r` while the agent holds the display and `rw` once the person takes it
    over (`set_driver`). KasmVNC reads the file again whenever it is written
    and applies it to every viewer already connected, so a take-over is live
    without a reconnect (VNCServerST.cxx, read at 1.5.2: an inotify watch,
    then `recheckPerms` on each client);
  * nothing else of KasmVNC is on: no web server (`-httpd` is not given — the
    web client is Pantheon's, `src/desktop_client.py`), no TLS on loopback, no
    owner API (no login has `o`), no failed-login lockout (the only client is
    this daemon, at 127.0.0.1), and `-publicIP 127.0.0.1`, because without it
    the server asks Google's STUN servers for its address at start — and exits
    when a machine with no internet gets no answer (iceip.cxx, read at 1.5.2;
    `Law 16` either way). It also opens a UDP port beside the websocket for a
    WebRTC-style path the client only uses when told to, which Pantheon's
    never is, and which answers nothing that has not logged in first.

**The browser has a display of its own** (`D-2026-11-01-01`): `XDisplay` with
the role "browser", made by `UbuntuSystem.browser_display` and started by the
agent's browser (`workstation/browser.py`), never by `wake`. The same KasmVNC
server and the same two logins, in its own files (`.Xauthority-browser`,
`<desktop root>/<uid>/browser-kasmpasswd`), with nothing on it but Firefox: no
desktop session, no window manager, no damage watch. It streams through
`ROUTES["browser_screen"]`, and one holder covers both displays. Without
KasmVNC it does not start (`unavailable`, with why), and the browser runs
headless: a screen nobody can watch is no use to anyone.

**The desktop is XFCE, themed to the cockpit** (`D-2026-10-31-02`; the admin
chose it, 2026-10-31, over a lighter desktop that clashed with the rest of
Pantheon). `xfce4-session` starts it as the account, under a session bus of
its own: xfwm4 with Pantheon's window frames and its compositor, the panel
along the bottom (the Pantheon menu, Terminal, Firefox, Files, the open
windows, the clock) and the wallpaper — and nothing open: an idle desktop
stays idle (`B1721`; the owner, *"Let it be idle"*). Every setting is a file
in the skeleton's `.config` (`skel/`), so "Reset to clean" restores the look
with the home, and the theme's files are made by
`scripts/make-workstation-theme.py`. A home made before this has none of those
files, and XFCE's panel would open on a question; the display gives it the
skeleton's `.config` once, as the account, before the session starts
(`add_desktop_settings`). A machine without XFCE (an image built before it, a
host whose operator skipped the packages) gets JWM, as before: a tray with a
Terminal and a Firefox button (`skel/.jwmrc`). The display starts on the
first `ensure` or the first screenshot or input, not on every command: a
person who only uses the shell does not pay for a desktop. A display whose X
server stopped is started again on its next use and says so in the log, with
how long it ran and its last words; a live-desktop server that keeps stopping
within a minute is given up for Xvfb (`B1721`), because each start is a new
session and a desktop that keeps reopening is the defect the person sees.
**Log Out ends the session, not the display** (the owner, 2026-11-16: a
black screen nothing brought back): the X server the viewer is joined to
stays, so a session that ended is started again on it, at once and on the
display's next use; one that keeps ending as it starts is left to the
person's Restart (`ROUTES["restart"]`), which starts the display from nothing.

**The grabber is `scrot`, measured** (2026-09-30, 1280x800 JWM desktop, three
runs each): scrot PNG 64-70 ms and JPEG q75 20-24 ms; `xwd` plus a
standard-library XWD-to-PNG converter 70-75 ms for PNG and no JPEG at all;
ImageMagick `import` 111-138 ms PNG, 64-80 ms JPEG. Installed size: scrot and
imlib2 0.9 MB, `x11-apps` (for `xwd`) 2.4 MB, ImageMagick with the Ghostscript
it pulls in about 64 MB. So both formats are real; neither is faked by MIME.
`scrot -` cannot be used: it opens `/dev/stdout` by path, and a pipe the root
daemon made is not the account's to open (measured: *access to stdout failed*).
The frame is written into the account's private runtime directory and read
back by the same process that wrote it.

**A still screen is not grabbed** (`B974`): each display has a damage watch
(`workstation/xdamage.py`, the X server's DAMAGE extension over the display's
own socket, with the cookie the daemon wrote), and a conditional screenshot
asks it before running `scrot`. Measured 2026-10-01 in the image (Xvfb, JWM
with its clock, the skeleton's terminal): 30 conditional screenshots of a still
desktop ran `scrot` 0 times, at 0.17-0.43 ms each, against 60-120 ms for a
grab at load 5; the mark it keeps adds about 10 ms to each grab (median 96 ms
against 86 ms, taken in turn). The XFCE desktop keeps it working, compositor
and all (measured 2026-10-31, Xvfb, the skeleton's settings): an idle desktop
drew nothing in 10 s (no blinking cursor, a clock that changes once a
minute), and typing in the terminal or hovering a title-bar button was seen
as a change.

`xdotool` sends input. Not with `--sync`: `mousemove --sync` to where the
pointer already is waits forever in the packaged 3.20160805 (measured), and
XTest events from one connection are processed in order anyway.

SUDO
====

One rule in `/etc/sudoers.d/pantheon-workstation`, for the group every account
is in, written by the daemon (never baked into the image) and validated with
`visudo -c` before it replaces the old file. The choice is kept in the homes
volume so a restart does not quietly change it. **Turning sudo off does not
undo what a root-equivalent agent already did** outside its home while it was
on; recreating the container does (`docker compose up -d --force-recreate
workstation`) — homes are in the volume and survive it.
"""
from __future__ import annotations

import base64
import collections
import contextlib
import ctypes
import errno
import hashlib
import grp
import json
import logging
import os
import pwd
import secrets
import select
import shutil
import signal
import socket
import stat
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable, Dict, Iterable, Iterator, List, Optional, Sequence, Tuple

from workstation import protocol as P
from workstation.agentd import Screen, System, WorkstationError

logger = logging.getLogger("pantheon.workstation.ubuntu")

UID_MIN = 20_000
UID_MAX = 59_999
AGENTS_GROUP = "pantheon-agents"
AGENTS_GID = 19_999
STATE_DIRNAME = ".pantheon-workstation"
SUDOERS_PATH = Path("/etc/sudoers.d/pantheon-workstation")
X_SOCKET_DIR = Path("/tmp/.X11-unix")
RUNTIME_ROOT = Path("/run/user")
SHELL = "/bin/bash"
SYSTEM_PATH = "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
XAUTH_NAME = b"MIT-MAGIC-COOKIE-1"
_FAMILY_WILD = 0xFFFF
_DISPLAY_START_S = 10.0
# `D-2026-10-31-01`. KasmVNC's X server, when the machine has it, and where
# each display's logins live (module docstring, THE DISPLAY).
KASMVNC_SERVER = "Xkasmvnc"
DESKTOP_ROOT = Path("/run/pantheon-desktop")
DESKTOP_KIND = "kasmvnc"
_KASM_SALT = "kasm"          # KasmVNC checks a login with crypt_r(secret, "$5$kasm$")
_DESKTOP_READY_S = 5.0
# `D-2026-10-31-02`. The desktop on the display: XFCE where the machine has it
# (`provision.sh`), JWM where it has not (module docstring, THE DISPLAY).
XFCE_SESSION = "xfce4-session"
FALLBACK_WM = "jwm"
# What `startxfce4` would set, which the session does not set for itself: the
# menu (garcon reads `XDG_MENU_PREFIX`) and the autostart entries for XFCE.
XFCE_ENV = {"XDG_CURRENT_DESKTOP": "XFCE", "XDG_SESSION_DESKTOP": "xfce",
            "DESKTOP_SESSION": "xfce", "XDG_MENU_PREFIX": "xfce-"}
# `G2` (`D-2026-11-01-04`). Every app the desktop starts is asked to tell the
# accessibility bus what it shows: GTK does anyway, Firefox only when asked
# (`GNOME_ACCESSIBILITY`), Qt only when asked (`QT_ACCESSIBILITY`). That tree
# is where the agent's numbered marks come from (`workstation/a11y_marks.py`).
A11Y_ENV = {"GNOME_ACCESSIBILITY": "1", "QT_ACCESSIBILITY": "1"}
# The system's own Python, the one PyGObject is installed for, which reads
# the tree as the account (`XDisplay.marks`).
A11Y_PYTHON = "/usr/bin/python3"
_A11Y_TIMEOUT_S = 8.0
# The skeleton's desktop settings, under the home: what a home made before the
# desktop was XFCE is given once (`UbuntuSystem.add_desktop_settings`).
DESKTOP_SETTINGS = ".config"
DESKTOP_SETTINGS_MARK = ".config/xfce4"
# `B1721`. Files the skeleton shipped and no longer ships, by their exact bytes
# (sha256): a home that still holds one unchanged loses it on the desktop's next
# start (`UbuntuSystem.retire_shipped_files`); a copy the person edited is
# theirs and stays. The terminal that opened with every desktop is the first:
# the owner, 2026-10-31, *"Let it be idle."*
RETIRED_HOME_FILES = {
    ".config/autostart/pantheon-terminal.desktop":
        "34023af3acfc051f5617482d8f693fb9f47aeca9cbcc332a708d9b6fc46e4ee7",
}
# `B1721`. A live-desktop server that stops within `_QUICK_DEATH_S` of
# starting, `_QUICK_DEATHS_MAX` times in a row, is not started again until the
# daemon restarts: the display is Xvfb (pictures) and says why. Every restart
# is a new desktop session, so a server that keeps dying is a desktop that
# keeps opening itself again.
_QUICK_DEATH_S = 60.0
_QUICK_DEATHS_MAX = 2
# Log Out (reported by the owner, 2026-11-16: *"I logged out of the VM... And
# now I'm in a blank (black) screen"*). Log Out ends the desktop session and
# leaves the X server the person's viewer is joined to, so an ended session is
# started again on that same server: by a watch on the session, a moment after
# it ends (`_SESSION_AGAIN_AFTER_S`, so its own clients finish leaving), and on
# the display's next use besides. A session that ends within `_SESSION_QUICK_S`
# of starting, `_SESSION_QUICK_MAX` times in a row, is broken rather than
# logged out of, and is not started in a loop: the display says so, and the
# person's Restart (`ROUTES["restart"]`) starts the desktop from nothing.
_SESSION_AGAIN_AFTER_S = 1.0
_SESSION_QUICK_S = 10.0
_SESSION_QUICK_MAX = 3
SESSION_ENDED = ("The desktop session ended {times} times as soon as it started, so it is not "
                 "started again by itself. Restart the workstation from its ⋯ menu.")
# `D-2026-11-01-01`. What a display is for: the account's desktop, or its
# browser's own screen — Firefox alone, with no desktop session around it
# (`workstation/browser.py`), streamed like the desktop. Each has its own X
# cookie and its own KasmVNC logins, so neither display's clients reach the
# other's.
# `B1751`: or the phone's — scrcpy alone on it, showing the account's Android
# emulator (`workstation/phone.py`), at the device's own shape.
DISPLAY_ROLES = ("desktop", "browser", "phone")
_AUTH_FILE = {"desktop": ".Xauthority", "browser": ".Xauthority-browser",
              "phone": ".Xauthority-phone"}
_LOGINS_FILE = {"desktop": "kasmpasswd", "browser": "browser-kasmpasswd",
                "phone": "phone-kasmpasswd"}
# What each kind of display says when it does not stream, and why.
_DISPLAY_SAYS = {
    "desktop": {
        "stopping": ("The live desktop stopped {times} times within a minute of starting{said}, "
                     "so this screen is shown as pictures until the workstation restarts."),
        "logins": "The live desktop's logins could not be written: {why}.",
        "failed": "The live desktop did not start ({why}), so this screen is shown as pictures.",
        "missing": ("This workstation has no KasmVNC, so its screen is shown as pictures. Rebuild "
                    "it to get the live desktop: docker compose up -d --build."),
        "none": "This screen has no live desktop; it is shown as pictures.",
    },
    "browser": {
        "stopping": ("The browser's live screen stopped {times} times within a minute of "
                     "starting{said}, so the browser is shown as pictures until the workstation "
                     "restarts."),
        "logins": "The logins of the browser's live screen could not be written: {why}.",
        "failed": ("The browser's live screen did not start ({why}), so the browser is shown "
                   "as pictures."),
        "missing": ("This workstation has no KasmVNC, so its browser is shown as pictures. "
                    "Rebuild it to see the browser live: docker compose up -d --build."),
        "none": "This browser has no live screen; it is shown as pictures.",
    },
    "phone": {
        "stopping": ("The phone's live screen stopped {times} times within a minute of "
                     "starting{said}, so it is not started again until the workstation "
                     "restarts."),
        "logins": "The logins of the phone's live screen could not be written: {why}.",
        "failed": "The phone's live screen did not start ({why}).",
        "missing": ("This workstation has no KasmVNC, so the phone has no screen to show on. "
                    "Rebuild it: docker compose up -d --build."),
        "none": "This phone has no live screen.",
    },
}
_WM_READY_S = 3.0
_XFCE_READY_S = 10.0
_INPUT_TIMEOUT_S = 15.0
_JPEG_QUALITY = 75


# ── the uid registry ──────────────────────────────────────────────────────────

def _id_in_use(uid: int) -> bool:
    """A uid or gid the system already gives to something else."""
    for lookup in (pwd.getpwuid, grp.getgrgid):
        try:
            lookup(uid)
            return True
        except KeyError:
            pass  # no such uid or gid: this lookup says the number is free
    return False


class AccountRegistry:
    """account name -> uid, kept in the homes volume (module docstring)."""

    def __init__(self, path: Path, homes: Path, *, lo: int = UID_MIN, hi: int = UID_MAX,
                 reserved: Iterable[int] = (),
                 id_in_use: Callable[[int], bool] = _id_in_use,
                 owner_of: Callable[[Path], int] = lambda p: p.lstat().st_uid) -> None:
        self.path = Path(path)
        self.homes = Path(homes)
        self.lo, self.hi = lo, hi
        self.reserved = {int(r) for r in reserved}
        self._id_in_use = id_in_use
        self._owner_of = owner_of
        self._lock = threading.Lock()
        self._map: Optional[Dict[str, int]] = None

    def _valid(self, name: object, uid: object) -> bool:
        return (isinstance(name, str) and bool(P.ACCOUNT_RE.match(name))
                and isinstance(uid, int) and not isinstance(uid, bool)
                and self.lo <= uid <= self.hi and uid not in self.reserved)

    def _clean(self, pairs: Iterable[Tuple[object, object]]) -> Dict[str, int]:
        out: Dict[str, int] = {}
        taken: set = set()
        for name, uid in sorted(pairs, key=lambda kv: str(kv[0])):
            if not self._valid(name, uid):
                logger.warning("ignoring registry entry %r -> %r: not an account in range", name, uid)
                continue
            if uid in taken:
                logger.warning("ignoring registry entry %r -> %r: uid already given", name, uid)
                continue
            out[str(name)] = int(uid)  # type: ignore[arg-type]
            taken.add(uid)
        return out

    def _from_homes(self) -> Dict[str, int]:
        pairs = []
        try:
            entries = sorted(self.homes.iterdir())
        except OSError:
            return {}
        for home in entries:
            if P.ACCOUNT_RE.match(home.name) and home.is_dir() and not home.is_symlink():
                try:
                    pairs.append((home.name, self._owner_of(home)))
                except OSError:
                    continue
        return self._clean(pairs)

    def _load(self) -> Dict[str, int]:
        if self._map is not None:
            return self._map
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
            entries = raw.get("accounts") if isinstance(raw, dict) else None
            if not isinstance(entries, dict):
                raise ValueError("no accounts table")
            self._map = self._clean((k, (v or {}).get("uid") if isinstance(v, dict) else None)
                                    for k, v in entries.items())
        except FileNotFoundError:
            self._map = self._from_homes()
            if self._map:
                self._save()
        except (OSError, ValueError) as e:
            logger.warning("the account registry at %s is unreadable (%s); rebuilding it from "
                           "the owners of the homes", self.path, e)
            self._map = self._from_homes()
            self._save()
        return self._map

    def _save(self) -> None:
        assert self._map is not None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        body = json.dumps({"version": 1, "accounts": {
            name: {"uid": uid} for name, uid in sorted(self._map.items())}}, indent=1)
        tmp = self.path.with_name(self.path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(body + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, self.path)

    def accounts(self) -> List[str]:
        with self._lock:
            return sorted(self._load())

    def get(self, account: str) -> Optional[int]:
        with self._lock:
            return self._load().get(account)

    def uid_for(self, account: str) -> int:
        """The account's uid: the recorded one, the one its home already has,
        or the lowest free one — recorded before it is returned."""
        if not P.ACCOUNT_RE.match(account or ""):
            raise WorkstationError("bad_request", f"“{account}” is not a workstation account.")
        with self._lock:
            known = self._load()
            if account in known:
                return known[account]
            used = set(known.values())
            home = self.homes / account
            uid: Optional[int] = None
            try:
                if home.is_dir() and not home.is_symlink():
                    owner = self._owner_of(home)
                    if self._valid(account, owner) and owner not in used:
                        uid = owner  # its files already say whose they are
            except OSError:
                pass
            if uid is None:
                uid = next((n for n in range(self.lo, self.hi + 1)
                            if n not in used and n not in self.reserved
                            and not self._id_in_use(n)), None)
            if uid is None:
                raise WorkstationError("unavailable", "The workstation has no free account "
                                                      "numbers left.")
            known[account] = uid
            self._save()
            return uid


# ── sudo ──────────────────────────────────────────────────────────────────────

def sudoers_text(on: bool) -> str:
    """The whole of the daemon's sudoers file. Written in both states, so
    reading it says which one the workstation is in."""
    head = ("# Written by the Pantheon workstation daemon (P20-01). Do not edit: it is\n"
            "# rewritten whenever an admin changes Settings -> Workstation -> sudo.\n")
    if on:
        return head + f"%{AGENTS_GROUP} ALL=(ALL:ALL) NOPASSWD: ALL\n"
    return head + "# sudo is off: workstation accounts may not use it.\n"


def write_sudoers(on: bool, path: Path = SUDOERS_PATH, *,
                  validate: Optional[Callable[[Path], bool]] = None) -> None:
    """Replace the file atomically. The temporary name has a dot in it, and
    sudo's `#includedir` skips any name with a dot, so a half-written file is
    never read."""
    path = Path(path)
    tmp = path.with_name("." + path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o440)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(sudoers_text(on))
    os.chmod(tmp, 0o440)
    check = validate if validate is not None else _visudo_ok
    if not check(tmp):
        tmp.unlink(missing_ok=True)
        raise WorkstationError("internal", "The sudo rule did not validate; nothing was changed.")
    os.replace(tmp, path)


def _visudo_ok(path: Path) -> bool:
    visudo = shutil.which("visudo")
    if not visudo:
        return True  # nothing to check with; the content is a constant above
    return subprocess.run([visudo, "-c", "-q", "-f", str(path)],
                          stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0


# ── acting as an account (module docstring: THE HOME, AND THE DAEMON) ─────────

_libc = None


def _fs_ids(uid: int, gid: int) -> None:
    """Set this thread's filesystem uid and gid. `setfsuid` is per thread in
    Linux and glibc does not broadcast it, so another request's thread is
    untouched; each call is checked, because the syscall reports failure only
    by not changing anything."""
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
    _libc.setfsgid(gid)
    _libc.setfsuid(uid)
    if _libc.setfsuid(0xFFFFFFFF) != uid or _libc.setfsgid(0xFFFFFFFF) != gid:
        raise WorkstationError("internal", "The workstation could not act as the account.")


#: `B2564`. `setgroups` by its number, so it changes this thread alone: the
#: glibc wrapper hands the change to every thread in the process.
_SETGROUPS_NR = {"x86_64": 116, "aarch64": 159}


def _thread_groups(gids: Sequence[int]) -> None:
    """This thread's supplementary groups — a shared project's Unix group
    (`B2564`), so its editors' file operations are judged by it as their
    commands are (`run_as`'s `--init-groups`). The daemon holds none of its
    own (`os.setgroups([])` at start), and each call is put back to none."""
    global _libc
    if _libc is None:
        _libc = ctypes.CDLL(None, use_errno=True)
    nr = _SETGROUPS_NR.get(os.uname().machine)
    if nr is None:
        if gids:
            raise WorkstationError("internal", "This workstation's processor cannot give a "
                                               "shared project's group to a file operation.")
        return
    arr = (ctypes.c_uint * max(len(gids), 1))(*gids)
    if _libc.syscall(nr, len(gids), arr) != 0:
        raise WorkstationError("internal", "The workstation could not act with the shared "
                                           "project's group.")


@contextlib.contextmanager
def fs_identity(uid: int, gid: int, groups: Sequence[int] = ()) -> Iterator[None]:
    """Filesystem access as `uid:gid` on this thread, with `groups` beside it
    (`B2564`), then back to root."""
    if groups:
        _thread_groups(list(groups))
    try:
        _fs_ids(uid, gid)
        try:
            yield
        finally:
            _fs_ids(0, 0)
    finally:
        if groups:
            _thread_groups([])


def kill_processes(uid: int, *, group: Optional[int] = None, proc: Path = Path("/proc"),
                   kill: Callable[[int, int], None] = os.kill, rounds: int = 50,
                   pause: float = 0.05) -> int:
    """SIGKILL every live process whose real, effective or saved uid is `uid`,
    until none is left — with `group`, only those that hold that group, which
    a process keeps from when it started. Read from `/proc`, so it needs no `pkill` in the image
    and a test can hand it a fake one. Zombies are skipped: they are already
    dead and only their parent can clear them."""
    killed = 0
    for _ in range(rounds):
        found = []
        try:
            entries = list(proc.iterdir())
        except OSError:
            return killed
        for entry in entries:
            if not entry.name.isdigit():
                continue
            try:
                status = (entry / "status").read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            uids: List[int] = []
            held: List[int] = []
            state = ""
            for line in status.splitlines():
                if line.startswith("Uid:"):
                    uids = [int(x) for x in line.split()[1:4] if x.isdigit()]
                elif line.startswith(("Gid:", "Groups:")):
                    held += [int(x) for x in line.split()[1:] if x.isdigit()]
                elif line.startswith("State:"):
                    state = line.split()[1] if len(line.split()) > 1 else ""
            if uid in uids and state not in ("Z", "X") and (group is None or group in held):
                found.append(int(entry.name))
        if not found:
            return killed
        for pid in found:
            try:
                kill(pid, signal.SIGKILL)
                killed += 1
            except (ProcessLookupError, PermissionError):
                # Gone between the read and the kill, or not ours to kill; the
                # next round reads /proc again and finds what is left.
                pass
        time.sleep(pause)
    return killed


# ── the X display ─────────────────────────────────────────────────────────────

def xauthority_entry(cookie: bytes, display: str = "") -> bytes:
    """One `.Xauthority` record: FamilyWild, so it matches however a client
    names the host, and an empty display number, which matches any — measured
    in the image with both the server (`-auth`) and a client (`xdotool`)."""
    def field(b: bytes) -> bytes:
        return struct.pack(">H", len(b)) + b
    return (struct.pack(">H", _FAMILY_WILD) + field(b"") + field(display.encode("ascii"))
            + field(XAUTH_NAME) + field(cookie))


def xdotool_argv(action: Dict) -> Tuple[List[str], Optional[bytes]]:
    """`(argv, stdin)` for one input action `agentd` has already validated.
    Coordinates are the screenshot's own pixels; the screen is the protocol's
    fixed size, so nothing is scaled."""
    name = action["action"]
    # A pause after moving and a held press, not `xdotool click`: its press
    # and release arrive together, and JWM's tray and GTK (Firefox) drop most
    # of them — measured 2026-09-30 on the tray's Terminal button: `click` 1
    # of 10 (and 1-3 of 6 with pauses before it), a 30-50 ms hold 10 of 10.
    move = lambda: ["mousemove", str(action["x"]), str(action["y"]), "sleep", _SETTLE]  # noqa: E731
    buttons = {"click": ("1", 1), "double_click": ("1", 2), "triple_click": ("1", 3),
               "right_click": ("3", 1), "middle_click": ("2", 1)}
    if name in buttons:
        button, times = buttons[name]
        presses: List[str] = []
        for n in range(times):
            # 80 ms apart keeps a triple click well inside GTK's 400 ms.
            presses += (["sleep", "0.08"] if n else []) + _press(button)
        return ["xdotool", *move(), *presses], None
    if name == "move":
        return ["xdotool", *move()[:3]], None
    if name == "drag":
        return ["xdotool", *move(), "mousedown", "1", "sleep", "0.1",
                "mousemove", str(action["to_x"]), str(action["to_y"]), "sleep", "0.1",
                "mouseup", "1"], None
    if name in ("mouse_down", "mouse_up"):
        pre = move() if "x" in action and "y" in action else []
        return ["xdotool", *pre, "mousedown" if name == "mouse_down" else "mouseup", "1"], None
    if name == "scroll":
        argv = ["xdotool", *move()]
        # X wheel buttons: 4 up, 5 down, 6 left, 7 right. `+dy` is down.
        for delta, neg, pos in ((action["dy"], "4", "5"), (action["dx"], "6", "7")):
            if delta:
                argv += ["click", "--repeat", str(abs(delta)), "--delay", "30",
                         pos if delta > 0 else neg]
        return argv, None
    if name == "type":
        text = action["text"]
        # Read from stdin, so text that starts with "-" is typed, not parsed.
        # 12 ms a key is xdotool's default; long text goes faster so the
        # protocol's largest (20,000 characters) finishes in about 20 s.
        delay = max(1, min(12, 20_000 // max(1, len(text))))
        return ["xdotool", "type", "--delay", str(delay), "--file", "-"], text.encode("utf-8")
    if name == "key":
        return ["xdotool", "key", "--clearmodifiers", "--delay", "40", *action["keys"].split()], None
    raise WorkstationError("bad_request", f"“{name}” is not something the display does.")


def read_display_number(fd: int, timeout: float) -> str:
    """What `Xvfb -displayfd` says, read up to its newline. The server writes
    the number and the newline in two calls and treats a failed second write
    as fatal, so closing the pipe after the first read killed the display it
    had just started (measured 2026-09-30: "Cannot write display number to
    fd 6", intermittently, one start in several)."""
    deadline = time.monotonic() + timeout
    got = b""
    while b"\n" not in got and len(got) < 32:
        left = deadline - time.monotonic()
        if left <= 0:
            break
        ready, _, _ = select.select([fd], [], [], left)
        if not ready:
            break
        chunk = os.read(fd, 32)
        if not chunk:
            break
        got += chunk
    return got.decode("ascii", "replace").strip()


# ── the live desktop: KasmVNC's logins (`D-2026-10-31-01`) ────────────────────

_CRYPT_ALPHABET = "./0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
# The order `crypt(3)`'s SHA-256 scheme writes the digest's bytes in, three at a time.
_CRYPT_ORDER = ((0, 10, 20), (21, 1, 11), (12, 22, 2), (3, 13, 23), (24, 4, 14),
                (15, 25, 5), (6, 16, 26), (27, 7, 17), (18, 28, 8), (9, 19, 29))


def sha256_crypt(secret: str, salt: str = _KASM_SALT) -> str:
    """`crypt(secret, "$5$<salt>$")` — glibc's SHA-256 scheme (Ulrich Drepper's
    specification, 5000 rounds, the default), which is what KasmVNC computes
    for a login and compares with the file (websocket.c, read at 1.5.2). Here
    because the standard library's `crypt` is gone from Python 3.13, and the
    daemon imports nothing outside it."""
    key = secret.encode("utf-8")
    salt_b = salt.encode("ascii")[:16]
    h = hashlib.sha256
    b = h(key + salt_b + key).digest()
    a = h(key + salt_b)
    n = len(key)
    while n > 32:
        a.update(b)
        n -= 32
    a.update(b[:n])
    n = len(key)
    while n:
        a.update(b if n & 1 else key)
        n >>= 1
    c = a.digest()
    p = (h(key * len(key)).digest() * (len(key) // 32 + 1))[:len(key)]
    s = (h(salt_b * (16 + c[0])).digest() * (len(salt_b) // 32 + 1))[:len(salt_b)]
    for i in range(5000):
        x = h(p if i & 1 else c)
        if i % 3:
            x.update(s)
        if i % 7:
            x.update(p)
        x.update(c if i & 1 else p)
        c = x.digest()

    def b64(b2: int, b1: int, b0: int, count: int) -> str:
        w = (b2 << 16) | (b1 << 8) | b0
        out = ""
        for _ in range(count):
            out += _CRYPT_ALPHABET[w & 0x3F]
            w >>= 6
        return out

    text = "".join(b64(c[i], c[j], c[k], 4) for i, j, k in _CRYPT_ORDER) + b64(0, c[31], c[30], 3)
    return f"$5${salt_b.decode('ascii')}${text}"


class DesktopLogins:
    """One display's two KasmVNC logins (module docstring, THE DISPLAY): the
    secrets, held here and nowhere else, and the file KasmVNC checks them
    against, which says who may drive."""

    def __init__(self, path: Path, gid: int, *, owner: int = 0) -> None:
        self.path = Path(path)
        self.gid = gid
        # Root's here (the daemon), so nothing the account runs can rewrite who
        # may drive. `D-2026-11-01-01`: Pantheon's own browser screen runs as
        # Pantheon itself (`src/local_browser.py`), which owns its own logins.
        self.owner = owner
        self._secrets = {viewer: secrets.token_urlsafe(24) for viewer in P.DESKTOP_VIEWERS}
        self._hashes = {viewer: sha256_crypt(secret) for viewer, secret in self._secrets.items()}

    def text(self, driving: bool) -> str:
        """The file: `user:hash:perms`, one line a login. `person` writes only
        while the person holds the display; `watch` never does."""
        return "".join(
            f"{viewer}:{self._hashes[viewer]}:{'rw' if viewer == 'person' and driving else 'r'}\n"
            for viewer in P.DESKTOP_VIEWERS)

    def write(self, driving: bool) -> None:
        """Written in place (truncated and rewritten, then closed), not
        replaced: KasmVNC watches the file for a write being closed, then
        reads it again for every viewer. The folder is root's and 0750, so
        nothing the account runs can put anything else at this path."""
        folder = self.path.parent
        folder.mkdir(parents=True, exist_ok=True)
        os.chown(folder, self.owner, self.gid, follow_symlinks=False)
        os.chmod(folder, 0o750)
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o640)
        try:
            os.fchown(fd, self.owner, self.gid)
            os.fchmod(fd, 0o640)
            os.write(fd, self.text(driving).encode("ascii"))
        finally:
            os.close(fd)

    def authorization(self, viewer: str) -> str:
        """The `Authorization` header that logs `viewer` in."""
        if viewer not in self._secrets:
            raise WorkstationError("bad_request",
                                   f"“viewer” is one of {', '.join(P.DESKTOP_VIEWERS)}.")
        token = base64.b64encode(f"{viewer}:{self._secrets[viewer]}".encode("ascii")).decode("ascii")
        return f"Basic {token}"


def free_port(host: str = "127.0.0.1") -> int:
    """A port nothing listens on now. The server binds it a moment later; one
    taken in between makes the server stop, and the start tries once more."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return s.getsockname()[1]


def kasmvnc_argv(server: str, *, displayfd: int, auth: Path, port: int,
                 logins: Path, size: Optional[Tuple[int, int]] = None) -> List[str]:
    """`Xkasmvnc`'s command line (module docstring, THE DISPLAY): the display
    Xvfb would be — the protocol's size, 24 bits, no TCP, the account's
    cookie, never reset — plus the stream on loopback behind the logins file,
    and nothing else of KasmVNC switched on. `B1751`: `size`, for the phone's
    screen, which is its device's shape."""
    width, height = size or (P.SCREEN_WIDTH, P.SCREEN_HEIGHT)
    return [server, "-displayfd", str(displayfd),
            "-geometry", f"{width}x{height}", "-depth", "24",
            "-nolisten", "tcp", "-auth", str(auth), "-noreset", "-dpi", "96",
            "-interface", "127.0.0.1", "-websocketPort", str(port),
            "-KasmPasswordFile", str(logins),
            # The websocket's Basic login is the gate; RFB's own is not asked for.
            "-SecurityTypes", "None",
            # The only client is this daemon, at 127.0.0.1: a lockout would lock it out.
            "-BlacklistThreshold", "0",
            # A person's two tabs and an admin watching are one desktop, not a fight.
            "-AlwaysShared",
            # The screen is the protocol's fixed size: the agent's coordinates depend on it.
            "-AcceptSetDesktopSize=0",
            # Without it the server asks Google's STUN servers for its address (`Law 16`).
            "-publicIP", "127.0.0.1"]


def xvfb_argv(*, displayfd: int, auth: Path) -> List[str]:
    """The display without a stream, where the machine has no KasmVNC."""
    return ["Xvfb", "-displayfd", str(displayfd), "-screen", "0",
            f"{P.SCREEN_WIDTH}x{P.SCREEN_HEIGHT}x24", "-nolisten", "tcp",
            "-auth", str(auth), "-noreset", "-dpi", "96"]


def desktop_session(which: Optional[Callable[[str], Optional[str]]] = None
                    ) -> Tuple[List[str], Dict[str, str]]:
    """`(argv, environment)` of the desktop a display starts (`D-2026-10-31-02`):
    XFCE's session where the machine has it, JWM where it has not."""
    if (which or shutil.which)(XFCE_SESSION):
        return [XFCE_SESSION], {**XFCE_ENV, **A11Y_ENV}
    return [FALLBACK_WM], dict(A11Y_ENV)


def copy_missing(src: Path, dest: Path) -> int:
    """Copy every file under `src` into `dest` that is not there yet, making
    the folders it needs; returns how many files it wrote. Nothing in `dest`
    is ever replaced, and nothing is reached through a link: a folder on the
    way that is a link, or not a folder, is passed over with all it would have
    held, and a file is opened with `O_NOFOLLOW | O_EXCL`. Run it as the
    account that owns `dest` (`fs_identity`): a link swapped in mid-walk then
    reaches only what the account could write anyway."""
    written = 0
    for root, dirs, files in os.walk(src):
        rel = Path(root).relative_to(src)
        here = dest / rel
        try:
            st = os.lstat(here)
        except FileNotFoundError:
            try:
                os.mkdir(here, os.stat(root).st_mode & 0o777)
            except OSError:
                dirs[:] = []
                continue
        except OSError:
            dirs[:] = []
            continue
        else:
            if not stat.S_ISDIR(st.st_mode):
                dirs[:] = []
                continue
        dirs.sort()
        for name in sorted(files):
            source = Path(root) / name
            if source.is_symlink() or not source.is_file():
                continue
            try:
                fd = os.open(here / name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW,
                             os.stat(source).st_mode & 0o777)
            except OSError:
                continue  # there already (never replaced), or not ours to make
            with os.fdopen(fd, "wb") as f:
                f.write(source.read_bytes())
            written += 1
    return written


def _answers(port: int, timeout: float) -> bool:
    """Whether something accepts a connection on 127.0.0.1:`port` within `timeout`."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.5):
                return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)


_SETTLE = "0.05"
_HOLD = "0.05"


def _press(button: str) -> List[str]:
    return ["mousedown", button, "sleep", _HOLD, "mouseup", button]


class XDisplay(Screen):
    """One account's display: the X server (KasmVNC's, or Xvfb), the desktop
    session (XFCE, or JWM) and what it starts, all as the account. Started
    lazily, restarted if it died.

    `D-2026-11-01-01`: or, of role "browser", the browser's own screen — the
    same X server under KasmVNC and nothing else on it: no desktop session, no
    window manager, only the Firefox `workstation/browser.py` starts there.
    Without KasmVNC it does not start at all (`unavailable`, with why), and the
    browser runs headless as it did before it had a screen: a screen nobody can
    watch is no use to anyone."""

    def __init__(self, system: "UbuntuSystem", account: str, role: str = "desktop") -> None:
        self.system = system
        self.account = account
        self.role = role if role in DISPLAY_ROLES else "desktop"
        # `B1751`: the screen's size — the protocol's, except the phone's,
        # which is its device's (`set_size`).
        self.width, self.height = P.SCREEN_WIDTH, P.SCREEN_HEIGHT
        self.number: Optional[int] = None
        self._procs: List[subprocess.Popen] = []
        self._lock = threading.Lock()
        # `B974`: the display's cookie, kept to open the damage watch with,
        # and the watch itself (None: this display cannot tell, so every
        # conditional screenshot grabs).
        self._cookie: Optional[bytes] = None
        self._watch = None
        # `D-2026-10-31-01`: the live desktop — the port KasmVNC streams on
        # and its logins, while it runs (None: no stream, and `_desktop_why`
        # says why); and whether the person drives, which outlives a restart
        # of the display and is the agent's again only when `set_driver` says.
        self._desktop: Optional[Tuple[int, DesktopLogins]] = None
        self._desktop_why = ""
        self._driving = False
        # `B1721`: when the X server started, what it last said on stderr, and
        # how many live-desktop servers in a row stopped soon after starting.
        self._started_at = 0.0
        self._server_tail: "collections.deque[str]" = collections.deque(maxlen=20)
        self._last_words = ""
        self._quick_deaths = 0
        # Log Out: the desktop session on the server, when it started, how
        # many in a row ended at once, and why it is no longer started again.
        # `_generation` changes whenever the display is stopped, so a watch
        # on a session from before then does nothing when that session ends.
        self._session: Optional[subprocess.Popen] = None
        self._session_started = 0.0
        self._session_quick = 0
        self._session_why = ""
        self._generation = 0

    @property
    def name(self) -> Optional[str]:
        return f":{self.number}" if self.number is not None and self.running() else None

    def set_size(self, size: Tuple[int, int]) -> None:
        """`B1751`. The phone's screen at its device's shape: a running screen
        of another size is stopped, and the next `start` makes it this one."""
        size = (int(size[0]), int(size[1]))
        with self._lock:
            if (self.width, self.height) == size:
                return
            self.width, self.height = size
            self._stop_locked()

    def running(self) -> bool:
        return bool(self._procs) and self._procs[0].poll() is None

    def auth_path(self) -> Path:
        return self.system.home(self.account) / _AUTH_FILE[self.role]

    def _files_as(self, uid: int):
        """Where the cookie is written as the account: `fs_identity`, unless
        the system says otherwise (Pantheon's own, which is one user)."""
        hook = getattr(self.system, "files_as", None)
        return hook(self.account) if callable(hook) else fs_identity(uid, uid)

    def _said(self, key: str, **fields: str) -> str:
        """A sentence about this display's stream, in its role's words."""
        return _DISPLAY_SAYS[self.role][key].format(**fields)

    def start(self) -> str:
        with self._lock:
            if self.running() and self.number is not None:
                # Log Out ended the session and left the server: the viewer
                # is joined to a bare root window until a session is back.
                if self._session_ended():
                    self._session_again_locked()
                return f":{self.number}"
            if self._procs:
                # Said, because a display that keeps stopping is otherwise a
                # mystery: -9 or -15 here means something outside the daemon
                # killed it. `B1721`: with how long it ran and its last words,
                # which were only ever logged at debug.
                lived = time.monotonic() - self._started_at
                self._last_words = " | ".join(list(self._server_tail)[-3:])[:300]
                logger.warning("display :%s for %s had stopped (exit %s) after %.0f s; starting it "
                               "again%s", self.number, self.account, self._procs[0].returncode,
                               lived, f". It last said: {self._last_words}" if self._last_words
                               else "")
                if self._desktop is not None and lived < _QUICK_DEATH_S:
                    self._quick_deaths += 1
                elif self._desktop is not None:
                    self._quick_deaths = 0
            self._stop_locked()
            prefix, env = self.system.run_as(self.account, with_display=False)
            auth = self.auth_path()
            uid = self.system.uid(self.account)
            try:
                with self._files_as(uid):
                    fd = os.open(auth, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW,
                                 0o600)
                    cookie = secrets.token_bytes(16)
                    with os.fdopen(fd, "wb") as f:
                        f.write(xauthority_entry(cookie))
            except OSError as e:
                raise WorkstationError("unavailable", f"The display's key could not be written to "
                                                      f"{auth}: {e.strerror or e}.")
            self._server_tail.clear()
            server, number, desktop = self._start_server(prefix, env, auth, uid)
            self._started_at = time.monotonic()
            self.number = number
            self._procs = [server]
            self._desktop = desktop
            self._cookie = cookie  # `B974`
            if self.role in ("browser", "phone"):
                # `D-2026-11-01-01`: nothing more on the browser's screen;
                # its Firefox is started there by `workstation/browser.py`.
                # `B1751`: nor on the phone's, where `workstation/phone.py`
                # starts scrcpy.
                logger.info("%s screen :%s started for %s, live on 127.0.0.1:%s", self.role,
                            self.number, self.account, desktop[0] if desktop else "-")
                return f":{self.number}"
            self._start_session_locked()
            self._open_watch()  # `B974`
            logger.info("display :%s started for %s%s", self.number, self.account,
                        f", live desktop on 127.0.0.1:{desktop[0]}" if desktop else "")
            return f":{self.number}"

    def _start_session_locked(self) -> None:
        """The desktop session on the running server, as the account, and a
        watch that starts it again when it ends (Log Out). Called with the
        lock held, by `start` and by `_session_again_locked`."""
        prefix, _ = self.system.run_as(self.account, with_display=False)
        _, denv = self.system.run_as(self.account)
        # `D-2026-10-31-02`: XFCE, or JWM on a machine without it.
        program, extra = desktop_session()
        xfce = program == [XFCE_SESSION]
        if xfce:
            self.system.add_desktop_settings(self.account)
            self.system.retire_shipped_files(self.account)  # `B1721`
        # A session bus of the account's own, so a second Firefox launch
        # finds the first one (without it: "Firefox is already running"),
        # and XFCE's settings daemon (xfconfd) has a bus to be started on.
        session = ["dbus-run-session", "--"] if shutil.which("dbus-run-session") else []
        self._procs = self._procs[:1]
        self._session = None
        try:
            proc = subprocess.Popen(
                [*prefix, *session, *program], env={**denv, **extra},
                cwd=str(self.system.home(self.account)),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, start_new_session=True)
        except OSError as e:
            logger.warning("desktop for %s did not start: %s", self.account, e)
            return
        self._procs.append(proc)
        self._session = proc
        self._session_started = time.monotonic()
        threading.Thread(target=self._watch_session, args=(proc, self._generation),
                         name=f"desktop-session-{self.account}", daemon=True).start()
        waited = self._wait_for_wm(prefix, denv, panel=xfce)
        logger.debug("desktop (%s) for %s ready after %.2f s", program[0], self.account, waited)

    def _session_ended(self) -> bool:
        """Whether this desktop's session ended (Log Out) and is to be
        started again: not on the browser's or the phone's screen, which have
        none, and not once it was given up as broken."""
        session = self._session
        return (self.role == "desktop" and session is not None and session.poll() is not None
                and not self._session_why)

    def _session_again_locked(self) -> None:
        """A new desktop session on the same server, which keeps the viewer
        joined — unless sessions keep ending as soon as they start, which is
        said (`desktop_why`) and left to the person's Restart."""
        lived = time.monotonic() - self._session_started
        code = self._session.returncode if self._session is not None else None
        self._session_quick = self._session_quick + 1 if lived < _SESSION_QUICK_S else 0
        if self._session_quick >= _SESSION_QUICK_MAX:
            self._session_why = SESSION_ENDED.format(times=self._session_quick)
            logger.warning("display :%s for %s: %s (last exit %s)", self.number, self.account,
                           self._session_why, code)
            return
        logger.info("the desktop session on :%s for %s ended (exit %s) after %.0f s; starting a "
                    "new one", self.number, self.account, code, lived)
        self._start_session_locked()

    def _watch_session(self, proc: subprocess.Popen, generation: int) -> None:
        """Wait for this session to end, then start it again (Log Out) — if
        the display it was on is still the one running, and nothing else
        started a session meanwhile."""
        wait = getattr(proc, "wait", None)
        if not callable(wait):
            return
        try:
            wait()
        except Exception:  # noqa: BLE001 — a session that cannot be waited for is not watched
            logger.debug("display for %s: its desktop session cannot be waited for",
                         self.account, exc_info=True)
            return
        time.sleep(_SESSION_AGAIN_AFTER_S)
        with self._lock:
            if (generation != self._generation or self._session is not proc
                    or not self.running() or not self._session_ended()):
                return
            try:
                self._session_again_locked()
            except Exception:  # noqa: BLE001 — the next use of the display tries again
                logger.warning("display :%s for %s: the desktop session could not be started "
                               "again", self.number, self.account, exc_info=True)

    def restart(self) -> str:
        """`ROUTES["restart"]`: this display from nothing — its server, its
        session, a new stream — and anything given up on it is tried again.
        Who drives is kept, as across any restart of the display."""
        with self._lock:
            self._stop_locked()
            self._quick_deaths = 0
            self._session_quick = 0
            self._session_why = ""
        return self.start()

    def _start_server(self, prefix: List[str], env: Dict[str, str], auth: Path,
                      uid: int) -> Tuple[subprocess.Popen, int, Optional[Tuple[int, DesktopLogins]]]:
        """The X server, as the account: KasmVNC's when the machine has it —
        tried twice, since the port it was given can be taken before it binds
        it — and Xvfb when it has not, or when KasmVNC will not start (said in
        the log and in `desktop`'s answer; the screen still works, as pictures).
        `D-2026-11-01-01`: the browser's screen is KasmVNC's or nothing — where
        it would be Xvfb this raises `unavailable` with why, and the browser
        runs headless."""
        kasm = shutil.which(KASMVNC_SERVER)
        self._desktop_why = ""
        if kasm and self._quick_deaths >= _QUICK_DEATHS_MAX:
            # `B1721`. Not a third time: each start was a new desktop session.
            self._desktop_why = self._said(
                "stopping", times=str(self._quick_deaths),
                said=f" (it said: {self._last_words})" if self._last_words else "")
            logger.warning("display for %s: %s", self.account, self._desktop_why)
        elif kasm:
            path_of = getattr(self.system, "logins_path", None)
            logins = DesktopLogins(path_of(self.account, self.role) if callable(path_of)
                                   else self.system.desktop_root / str(uid) / _LOGINS_FILE[self.role],
                                   getattr(self.system, "logins_gid", uid),
                                   owner=getattr(self.system, "logins_owner", 0))
            try:
                logins.write(self._driving)
            except OSError as e:
                self._desktop_why = self._said("logins", why=str(e.strerror or e))
                logger.warning("display for %s: %s", self.account, self._desktop_why)
            else:
                why = ""
                for _attempt in (1, 2):
                    port = free_port()
                    started, why = self._spawn(
                        prefix, env, "Xkasmvnc",
                        lambda fd, port=port: kasmvnc_argv(kasm, displayfd=fd, auth=auth, port=port,
                                                           logins=logins.path,
                                                           size=(self.width, self.height)))
                    if started is not None:
                        proc, number = started
                        if _answers(port, _DESKTOP_READY_S):
                            return proc, number, (port, logins)
                        why = f"nothing answered on its port ({port})"
                        _stop(proc)
                self._desktop_why = self._said("failed", why=why or "no reason given")
                logger.warning("display for %s: %s", self.account, self._desktop_why)
        else:
            self._desktop_why = (getattr(self.system, "no_kasmvnc_why", None)
                                 or self._said("missing"))
        if self.role in ("browser", "phone"):  # `B1751`: the phone's, the same way
            raise WorkstationError("unavailable", self._desktop_why)
        started, why = self._spawn(prefix, env, "Xvfb",
                                   lambda fd: xvfb_argv(displayfd=fd, auth=auth))
        if started is None:
            raise WorkstationError("unavailable", "The display did not start"
                                   + (f": {why}" if why else "."))
        return started[0], started[1], None

    def _spawn(self, prefix: List[str], env: Dict[str, str], label: str,
               argv: Callable[[int], List[str]]) -> Tuple[Optional[Tuple[subprocess.Popen, int]], str]:
        """Start one X server as the account — `argv(fd)` is its command line
        for the pipe it writes its number to — and read that number:
        `((proc, number), "")`, or `(None, what it said)` when it did not start."""
        read_fd, write_fd = os.pipe()
        try:
            proc = subprocess.Popen(
                [*prefix, *argv(write_fd)],
                env=env, cwd=str(self.system.home(self.account)), pass_fds=(write_fd,),
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                start_new_session=True)
        except OSError as e:
            os.close(read_fd)
            os.close(write_fd)
            return None, str(e)
        os.close(write_fd)
        try:
            text = read_display_number(read_fd, _DISPLAY_START_S)
        finally:
            os.close(read_fd)
        if not text.isdigit():
            return None, _stop(proc, collect=True)
        if proc.stderr is not None:
            # Nothing reads it after start-up; a full pipe would stall the server.
            threading.Thread(target=_drain, args=(proc.stderr, f"{label} {self.account}",
                                                  self._server_tail),
                             daemon=True).start()
        return (proc, int(text)), ""

    # -- `D-2026-10-31-01`: the live desktop ----------------------------------

    @property
    def desktop_kind(self) -> Optional[str]:
        return DESKTOP_KIND if self._desktop is not None and self.running() else None

    @property
    def desktop_why(self) -> str:
        return self._session_why or self._desktop_why or self._said("none")

    def desktop(self, viewer: str) -> Tuple[int, str]:
        """`(port, Authorization)` for `viewer` on this display's stream,
        starting the display first if it is not running."""
        self.start()
        desktop = self._desktop
        if desktop is None or not self.running():
            raise WorkstationError("unavailable", self.desktop_why)
        port, logins = desktop
        return port, logins.authorization(viewer)

    def set_driver(self, person: bool) -> None:
        """Whether the person drives: their login may write while they hold
        the display, and only watches otherwise. Kept for the display's next
        start too, so a restart does not hand a person's mouse back to them
        or take it away."""
        with self._lock:
            self._driving = bool(person)
            if self._desktop is not None:
                try:
                    self._desktop[1].write(self._driving)
                except OSError as e:
                    logger.warning("display for %s: who drives could not be written: %s",
                                   self.account, e)

    # -- `B974`: whether the screen moved, without a grab ---------------------

    def _open_watch(self) -> None:
        """The damage watch on this display (`workstation/xdamage.py`), through
        its own socket with the cookie written above. A watch that cannot be
        opened is a line in the log, and this display then grabs every time."""
        from workstation import xdamage
        if self._watch is not None:
            self._watch.close()
        self._watch = None
        try:
            self._watch = xdamage.DamageWatch(str(X_SOCKET_DIR / f"X{self.number}"),
                                              self._cookie or b"")
        except xdamage.XError as e:
            logger.warning("display :%s for %s: %s; every screenshot is a grab",
                           self.number, self.account, e)

    def mark(self):
        watch = self._watch
        return watch.mark() if watch is not None and self.running() else None

    def settle(self, mark):
        watch = self._watch
        return watch.settle(mark) if watch is not None and mark is not None else None

    def unchanged(self, mark) -> bool:
        watch = self._watch
        # A mark from a display that has since stopped belongs to a watch
        # that is closed, and is never unchanged (`DamageWatch.unchanged`).
        return bool(watch is not None and self.running() and watch.unchanged(mark))

    def _wait_for_wm(self, prefix: List[str], env: Dict[str, str], *, panel: bool = False,
                     limit: Optional[float] = None) -> float:
        """Until the window manager has taken the screen, so the first click
        after a start lands on a tray rather than a bare root window —
        measured 2026-09-30: an input sent as the display started missed the
        tray every time. The probe is the EWMH desktop count, which the root
        window has only once a manager set it: `xdotool get_num_desktops`
        fails before JWM and answers 1 about 100 ms after it starts.

        With XFCE (`panel`, `D-2026-10-31-02`) also until its panel is on the
        screen: xfwm4 sets the count before the panel maps, and the panel is
        what a first click is for. Measured 2026-10-31 on an idle Xvfb: the
        count after 0.3 s, the panel after 0.5 s, the terminal after 0.8 s; the
        limit is 10 s for a loaded machine."""
        if limit is None:
            limit = _XFCE_READY_S if panel else _WM_READY_S
        probes = [["xdotool", "get_num_desktops"]]
        if panel:
            probes.append(["xdotool", "search", "--onlyvisible", "--class", "xfce4-panel"])
        started = time.monotonic()
        while time.monotonic() - started < limit:
            if all(subprocess.run([*prefix, *probe], env=env, stdout=subprocess.DEVNULL,
                                  stderr=subprocess.DEVNULL,
                                  cwd=str(self.system.home(self.account))).returncode == 0
                   for probe in probes):
                time.sleep(0.2)  # the tray is drawn just after the check window
                break
            time.sleep(0.05)
        return time.monotonic() - started

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()

    def _stop_locked(self) -> None:
        if self._watch is not None:  # `B974`
            self._watch.close()
            self._watch = None
        self._generation += 1   # a watch on a session from before this does nothing
        for proc in reversed(self._procs):
            _stop(proc)
        self._procs = []
        self._session = None
        self.number = None
        self._desktop = None  # its logins die with it; the next start makes new ones

    def _run(self, argv: Sequence[str], stdin: Optional[bytes], timeout: float) -> bytes:
        """Run an X client as the account on this display. If the server
        stopped between starting and using it, start it once more — once."""
        for attempt in (1, 2):
            display = self.start()
            prefix, env = self.system.run_as(self.account, with_display=False)
            env.update(DISPLAY=display, XAUTHORITY=str(self.auth_path()))
            try:
                done = subprocess.run([*prefix, *argv], env=env, input=stdin,
                                      stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                      cwd=str(self.system.home(self.account)), timeout=timeout)
            except subprocess.TimeoutExpired:
                raise WorkstationError("unavailable", "The display did not answer in time.")
            except OSError as e:
                raise WorkstationError("unavailable", f"The display could not be reached: {e}.")
            if done.returncode == 0:
                return done.stdout
            if attempt == 1 and not self.running():
                continue
            why = done.stderr.decode("utf-8", "replace").strip().splitlines()
            raise WorkstationError("unavailable", "The display refused that"
                                   + (f": {why[-1]}" if why else "."))
        raise WorkstationError("unavailable", "The display keeps stopping.")  # pragma: no cover

    def grab(self, fmt: str) -> Tuple[bytes, str]:
        ext, mime, quality = (("jpg", "image/jpeg", ["-q", str(_JPEG_QUALITY)]) if fmt == "jpeg"
                              else ("png", "image/png", []))
        runtime = self.system.runtime_dir(self.account)
        target = runtime / f"pantheon-screen-{secrets.token_hex(6)}.{ext}"
        # One process, as the account, writes the frame into its own 0700
        # runtime directory and hands the bytes back (`scrot -` cannot write
        # to a pipe the root daemon made — module docstring).
        script = 'scrot -o -z "$@" "$F" && cat "$F"; rc=$?; rm -f "$F"; exit $rc'
        data = self._run(["env", f"F={target}", "sh", "-c", script, "sh", *quality], None, 20.0)
        if not data:
            raise WorkstationError("unavailable", "The display gave back an empty picture.")
        return data, mime

    def marks(self) -> Dict:
        """`G2` (`D-2026-11-01-04`). What on this display can be clicked or
        typed into, read from its accessibility tree as the account — the
        reader is fed on stdin, so the account needs to read nothing of the
        daemon's (`workstation/a11y_marks.py`). The browser's own screen has
        no desktop session and no tree: its marks come from its page."""
        if self.role == "browser":
            raise WorkstationError("unavailable", "The browser's screen is marked from its page.")
        if self.role == "phone":  # `B1751`
            raise WorkstationError("unavailable", "The phone's screen is marked from its own "
                                                  "UI tree.")
        from workstation import a11y_marks
        source = Path(a11y_marks.__file__).read_bytes()
        python = A11Y_PYTHON if os.path.exists(A11Y_PYTHON) else (shutil.which("python3") or "python3")
        raw = self._run([python, "-I", "-"], source, _A11Y_TIMEOUT_S)
        try:
            got = json.loads(raw.decode("utf-8", "replace") or "{}")
        except ValueError:
            raise WorkstationError("unavailable", "The accessibility tree answered in a way that "
                                                  "could not be read.")
        if not isinstance(got, dict):
            raise WorkstationError("unavailable", "The accessibility tree answered nothing.")
        return got

    def windows(self) -> List[str]:
        """The titles of the application windows on this desktop, minimised
        ones too, for `ROUTES["power"]`: what a restart would close. Only a
        window the window manager gave a desktop counts, so not the panel, the
        wallpaper or a helper. A display that is not up is not started."""
        if self.role != "desktop" or not self.running():
            return []
        titles: List[str] = []
        try:
            count = int(self._run(["xdotool", "get_num_desktops"], None, 5.0).strip() or 1)
        except (WorkstationError, ValueError):
            count = 1
        for desktop in range(max(1, min(count, 8))):
            try:
                out = self._run(["xdotool", "search", "--desktop", str(desktop), "--name", ".",
                                 "getwindowname", "%@"], None, 5.0)
            except WorkstationError:
                continue  # xdotool answers 1 for "no window there"
            titles += [t.strip()[:200] for t in out.decode("utf-8", "replace").splitlines() if t.strip()]
        return titles

    def send(self, action: Dict) -> None:
        argv, stdin = xdotool_argv(action)
        timeout = 60.0 if action["action"] == "type" else _INPUT_TIMEOUT_S
        self._run(argv, stdin, timeout)


def _drain(stream, label: str = "", tail=None) -> None:
    """Read a child's stderr to the end so a full pipe never stalls it, and
    keep what it says in the daemon's log at debug level — and, with `tail`
    (a bounded deque), its last lines, for the warning when it stops (`B1721`)."""
    try:
        for line in iter(stream.readline, b""):
            text = line.decode("utf-8", "replace").rstrip()
            logger.debug("%s: %s", label, text)
            if tail is not None and text:
                tail.append(text)
    except (OSError, ValueError):
        pass  # the pipe was closed under us by `_stop`: the child is gone


def _unlink_if_digest(root: Path, rel: str, digest: str) -> bool:
    """Unlink `root/rel` when its bytes hash to `digest`, opening every folder
    on the way and the file itself without following a link; False when it is
    not there, is not a plain file, or differs (`B1721`)."""
    flags = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_DIRECTORY", 0)
    parts = rel.split("/")
    fds: List[int] = []
    try:
        fds.append(os.open(root, flags))
        for part in parts[:-1]:
            fds.append(os.open(part, flags, dir_fd=fds[-1]))
        fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW, dir_fd=fds[-1])
        try:
            if not stat.S_ISREG(os.fstat(fd).st_mode):
                return False
            h = hashlib.sha256()
            for block in iter(lambda: os.read(fd, 65536), b""):
                h.update(block)
        finally:
            os.close(fd)
        if h.hexdigest() != digest:
            return False
        os.unlink(parts[-1], dir_fd=fds[-1])
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        if e.errno in (errno.ELOOP, errno.ENOTDIR):
            return False   # a link or a file where a folder should be: not ours
        raise
    finally:
        for f in reversed(fds):
            os.close(f)


def _stop(proc: subprocess.Popen, *, collect: bool = False) -> str:
    """End a process group; with `collect`, what it said on stderr."""
    for sig, wait in ((signal.SIGTERM, 2.0), (signal.SIGKILL, 2.0)):
        if proc.poll() is not None:
            break
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass  # already exited; `wait` below reaps it either way
        try:
            proc.wait(timeout=wait)
        except subprocess.TimeoutExpired:
            continue
    if collect and proc.stderr is not None:
        try:
            lines = proc.stderr.read().decode("utf-8", "replace").strip().splitlines()
            return lines[-1] if lines else ""
        except (OSError, ValueError):
            return ""
    return ""


# ── the system ────────────────────────────────────────────────────────────────

class UbuntuSystem(System):
    """A Unix account and an X display per person (module docstring)."""

    backend = "container"

    def __init__(self, homes: Path = Path("/home"), *, skeleton: Path = Path("/etc/skel"),
                 sudo_default: bool = True, network: str = "full",
                 reserved_ids: Iterable[int] = (), sudoers_path: Path = SUDOERS_PATH,
                 runtime_root: Path = RUNTIME_ROOT, desktop_root: Path = DESKTOP_ROOT,
                 prepare: bool = True) -> None:
        super().__init__()
        self.homes = Path(homes)
        # `D-2026-10-31-01`: where each display's KasmVNC logins are kept, root's.
        self.desktop_root = Path(desktop_root)
        self.skeleton = Path(skeleton)
        self.network = network if network in P.NETWORK_MODES else "full"
        self.state_dir = self.homes / STATE_DIRNAME
        self.sudoers_path = Path(sudoers_path)
        self.runtime_root = Path(runtime_root)
        self.registry = AccountRegistry(self.state_dir / "accounts.json", self.homes,
                                        reserved=reserved_ids)
        self._accounts_lock = threading.Lock()
        self._ready: set = set()
        self._displays: Dict[str, XDisplay] = {}
        # `D-2026-11-01-01`: each account's browser screen, started by its browser.
        self._browser_displays: Dict[str, XDisplay] = {}
        self._phone_displays: Dict[str, XDisplay] = {}  # `B1751`
        # `B1751`: what an account's shell gets so its `adb` reaches its own
        # phone (`Phones.env_of`), set by the daemon.
        self.phone_env: Callable[[str], Dict[str, str]] = lambda account: {}
        self._acting = threading.local()
        self._shared_gids: Dict[str, int] = {}   # `B2564`: slug -> its editors' group
        self.sudo = self._persisted_sudo(sudo_default)
        # `P20-06`: the last mode Pantheon set, kept like `sudo`; what is in
        # force is what the kernel says after `_hold_network` (None: not held).
        self.network = self._persisted_network(self.network)
        self._network_in_force: Optional[str] = None
        self._closed_held: Optional[List[str]] = None  # `B2791`
        if prepare:
            self.prepare()

    # -- start-up ---------------------------------------------------------------

    def prepare(self) -> None:
        """What the machine needs before the first request: the agents' group,
        the X socket directory, no supplementary groups on the daemon (so a
        thread acting as an account has only that account's groups), and the
        sudo rule the persisted setting says."""
        if os.geteuid() != 0:
            raise WorkstationError("unavailable", "The Ubuntu workstation runs as root: it makes "
                                                  "an account for each person.")
        self.homes.mkdir(parents=True, exist_ok=True)
        self.state_dir.mkdir(mode=0o700, exist_ok=True)
        os.chmod(self.state_dir, 0o700)
        try:
            grp.getgrnam(AGENTS_GROUP)
        except KeyError:
            _run_root(["groupadd", "-g", str(AGENTS_GID), AGENTS_GROUP])
        X_SOCKET_DIR.mkdir(parents=True, exist_ok=True)
        os.chown(X_SOCKET_DIR, 0, 0)
        os.chmod(X_SOCKET_DIR, 0o1777)
        self.runtime_root.mkdir(parents=True, exist_ok=True)
        self.desktop_root.mkdir(mode=0o755, parents=True, exist_ok=True)
        os.chown(self.desktop_root, 0, 0)
        os.chmod(self.desktop_root, 0o755)
        os.setgroups([])
        # `B1424`. What anyone here makes is the maker's and its group's, and
        # nobody else's: a person's projects folder is setgid to Pantheon's
        # group, so with this mask what they build there is Pantheon's to
        # read and write and no other account's. Inherited by every command.
        os.umask(0o007)
        write_sudoers(self.sudo, self.sudoers_path)
        self._hold_network(self.network)  # `P20-06`
        try:        # `B2791`: what was closed is closed again before the first request
            self._hold_closed(json.loads(self._closed_path().read_text(encoding="utf-8")))
        except FileNotFoundError:
            pass    # nothing was ever closed here
        except (OSError, ValueError) as e:
            logger.error("the closed ranges kept here could not be read: %s", e)

    def _settings_path(self) -> Path:
        return self.state_dir / "settings.json"

    def _persisted_sudo(self, default: bool) -> bool:
        try:
            value = json.loads(self._settings_path().read_text(encoding="utf-8")).get("sudo")
        except (OSError, ValueError, AttributeError):
            return bool(default)
        return value if isinstance(value, bool) else bool(default)

    # -- the System interface ---------------------------------------------------

    def home(self, account: str) -> Path:
        return self.homes / account

    def accounts(self) -> List[str]:
        return self.registry.accounts()

    def uid(self, account: str) -> int:
        uid = self.registry.get(account)
        if uid is None:
            raise WorkstationError("not_found", f"There is no workstation account {account}.")
        return uid

    def ensure(self, account: str) -> Dict:
        home = self.home(account)
        with self._accounts_lock:
            if account in self._ready and home.is_dir():
                return {"home": str(home), "display": self._display_name(account),
                        "created": False}
            uid = self.registry.uid_for(account)
            self._unix_account(account, uid)
            created = not os.path.lexists(home)
            if created:
                self._fill_home(home, uid)
            else:
                # The home itself is the daemon's to keep right; what is in it
                # is the person's, and is not walked. (Linux cannot chmod a
                # symlink; a home that is one is left for `reset` to replace.)
                os.chown(home, uid, uid, follow_symlinks=False)
                if not home.is_symlink():
                    os.chmod(home, 0o700)
            self.runtime_dir(account)
            self._ready.add(account)
        return {"home": str(home), "display": self._display_name(account), "created": created}

    def make_project_dirs(self, account: str) -> List[Path]:
        """`B1424`. The account's own projects folder: made by root, the
        account's, in Pantheon's group, `2770`. Put right on every call —
        Pantheon's start-up repair, or an admin with sudo, may have moved it —
        but only the folder: what is in it is the person's and is not walked."""
        uid = self.registry.get(account)
        name = P.project_folder_of(account)
        for root in self.shared_roots:
            root = Path(root)
            if not root.is_dir():
                continue
            real_root = Path(os.path.realpath(root))
            folder = real_root / name
            try:
                # The root itself: Pantheon's group may list and add to it;
                # anyone else may only pass through it to their own folder, so
                # nobody learns from `ls /projects` who else works here.
                if self.projects_gid is not None:
                    os.chown(real_root, -1, self.projects_gid)
                os.chmod(real_root, 0o771)
                if os.path.islink(folder):
                    logger.warning("projects folder %s is a symlink; left alone and not "
                                   "admitted", folder)
                    continue
                if not os.path.lexists(folder):
                    folder.mkdir()
                if uid is not None:
                    gid = self.projects_gid if self.projects_gid is not None else uid
                    if (self.projects_gid is None and self.backend == "vm"
                            and not self.sudo_locked_off):
                        # Inside a VM backend's machine the folder is the
                        # host's own, shared over 9p, and the host has already
                        # given it to Pantheon's group (`vm.project_share`).
                        # The machine knows no pairing group, and a chown here
                        # lands on the host as it is: giving the folder to the
                        # account's own group locked Pantheon out of it, so
                        # Connect USB said "Permission denied: <folder>"
                        # (owner's Windows host, 2026-11-21). Keep the host's.
                        # Not on the machine several people share: there no
                        # group is reserved for Pantheon, so the host's number
                        # can be another account's own group here.
                        held = os.stat(folder, follow_symlinks=False).st_gid
                        if held != 0:
                            gid = held
                    os.chown(folder, uid, gid, follow_symlinks=False)
                    os.chmod(folder, 0o2770)
            except OSError as e:
                logger.warning("projects folder %s not made ready: %s", folder, e)
        return self.project_dirs(account)

    def make_shared_dirs(self) -> None:
        """`B2564`. The folder every shared Code project is in, `0771` like the
        projects root (anyone passes through, only Pantheon's group lists it),
        and each project's folder, given to a Unix group of the accounts that
        edit it (`protocol.shared_project_group`), `2770`: setgid, so what any
        of them makes there is the group's too, and with the daemon's mask
        theirs to change and nobody else's. Put right on every call; an account
        with no home here yet joins its groups when it is made (`ensure`)."""
        root = self.shared_root()
        if root is None:
            return
        try:
            root.mkdir(exist_ok=True)
            os.chown(root, 0, self.projects_gid if self.projects_gid is not None else 0,
                     follow_symlinks=False)
            os.chmod(root, 0o771)
        except OSError as e:
            logger.warning("shared projects folder %s not made ready: %s", root, e)
            return
        gids: Dict[str, int] = {}
        for slug, accounts in sorted(self.shared_projects.items()):
            group = P.shared_project_group(slug)
            folder = root / slug
            try:
                try:
                    gid = grp.getgrnam(group).gr_gid
                except KeyError:
                    _run_root(["groupadd", group])
                    gid = grp.getgrnam(group).gr_gid
                here = [a for a in accounts if self._has_unix_account(a)]
                _run_root(["gpasswd", "-M", ",".join(here), group])
                if os.path.islink(folder):
                    logger.warning("shared project %s is a symlink; left alone and not "
                                   "admitted", folder)
                    continue
                if not os.path.lexists(folder):
                    folder.mkdir()
                owner = self.registry.get(accounts[0]) if accounts else None
                os.chown(folder, owner if owner is not None else 0, gid, follow_symlinks=False)
                os.chmod(folder, 0o2770)
                gids[slug] = gid
            except (OSError, WorkstationError, KeyError) as e:
                logger.warning("shared project %s not made ready: %s", folder, e)
        self._shared_gids = gids

    def set_shared_projects(self, projects) -> None:
        """The map, the folders and their groups (`make_shared_dirs`), and the
        end of what a project taken back leaves: a group whose project is not
        shared any more is emptied, and a process keeps the groups it started
        with, so those of whoever lost one are ended."""
        prefix = P.shared_project_group("x-00000000")[:-len("x-00000000")]
        before = [(g.gr_name, g.gr_name[len(prefix):], g.gr_gid, list(g.gr_mem)) for g in grp.getgrall()
                  if g.gr_name.startswith(prefix) and P.SHARED_PROJECT_RE.match(g.gr_name[len(prefix):])]
        super().set_shared_projects(projects)
        for name, slug, gid, members in before:
            try:
                if slug not in self.shared_projects and members:
                    _run_root(["gpasswd", "-M", "", name])
                for account in members:
                    if account not in self.shared_projects.get(slug, ()):
                        kill_processes(pwd.getpwnam(account).pw_uid, group=gid)
            except (OSError, WorkstationError, KeyError) as e:
                logger.warning("what %s held of shared project %s was not ended: %s",
                               ", ".join(members), slug, e)

    def _has_unix_account(self, account: str) -> bool:
        try:
            pwd.getpwnam(account)
            return True
        except KeyError:
            return False

    def wake(self, account: str) -> Optional[str]:
        try:
            return self.screen(account).start()
        except Exception as e:  # noqa: BLE001 — `System.wake`: never takes `ensure` down
            logger.warning("display for %s did not start: %s", account,
                           getattr(e, "message", None) or e)
            return None

    def add_desktop_settings(self, account: str) -> int:
        """Give a home made before the desktop was XFCE the skeleton's
        `.config` (`D-2026-10-31-02`): once, while the home has no
        `.config/xfce4` at all, so a person who later changes or removes a
        setting keeps their change. Without it XFCE's panel opens on a question
        ("the default config, or one empty panel?") and the rest is stock.
        Copied as the account, never over a file it already has
        (`copy_missing`); returns how many files were added."""
        src = self.skeleton / DESKTOP_SETTINGS
        if not src.is_dir():
            return 0
        home = self.home(account)
        uid = self.uid(account)
        try:
            with fs_identity(uid, uid):
                if (home.is_symlink() or not home.is_dir()
                        or os.path.lexists(home / DESKTOP_SETTINGS_MARK)):
                    return 0
                added = copy_missing(src, home / DESKTOP_SETTINGS)
        except OSError as e:
            logger.warning("desktop settings for %s could not be added: %s", account, e)
            return 0
        if added:
            logger.info("gave %s's home the desktop's settings (%d files)", account, added)
        return added

    def retire_shipped_files(self, account: str) -> int:
        """`B1721`. Remove from the home every `RETIRED_HOME_FILES` entry that
        is still exactly what the skeleton shipped. As the account, through no
        link at any step (each folder opened `O_NOFOLLOW` from the one before),
        and a file whose bytes differ is the person's and is left. Returns how
        many were removed."""
        home = self.home(account)
        uid = self.uid(account)
        removed = 0
        try:
            with fs_identity(uid, uid):
                if home.is_symlink() or not home.is_dir():
                    return 0
                for rel, digest in RETIRED_HOME_FILES.items():
                    if _unlink_if_digest(home, rel, digest):
                        removed += 1
        except OSError as e:
            logger.warning("retired desktop files for %s could not be removed: %s", account, e)
            return removed
        if removed:
            logger.info("removed %d file(s) the desktop no longer ships from %s's home",
                        removed, account)
        return removed

    def starting_points_dir(self) -> Optional[Path]:
        """`B1733`. Root's, in the state folder beside the homes (`0700`), so
        no account can read or change what it will be reset to."""
        return self.state_dir / "starting-points"

    def save_starting_point(self, account: str) -> Dict:
        """`B1733`. The base class's copy of the home, asked as root: every
        file in it, whatever its mode."""
        self.ensure(account)
        return super().save_starting_point(account)

    def reset(self, account: str) -> None:
        self.ensure(account)
        display = self._displays.get(account)
        if display:
            display.stop()
        screen = self._browser_displays.get(account)  # `D-2026-11-01-01`
        if screen:
            screen.stop()
        screen = self._phone_displays.get(account)  # `B1751`
        if screen:
            screen.stop()
        uid = self.uid(account)
        with self._accounts_lock:
            kill_processes(uid)
            home = self.home(account)
            if os.path.lexists(home):
                try:
                    if home.is_symlink():
                        home.unlink()
                    else:
                        shutil.rmtree(home)
                except OSError as e:
                    raise WorkstationError("unavailable", f"The home could not be cleared: {e}.")
            # `B1733`: the person's own starting point, when they saved one.
            self._fill_home(home, uid, source=self.starting_home(account))
            runtime = self.runtime_root / str(uid)
            shutil.rmtree(runtime, ignore_errors=True)
            shutil.rmtree(self.desktop_root / str(uid), ignore_errors=True)
            self.runtime_dir(account)
        # The protocol says a reset restarts the display (`ROUTES["reset"]`),
        # so it does, whether or not one was running: "Reset to clean" ends on
        # the desktop a new person starts with.
        self.wake(account)

    def run_as(self, account: str, *, with_display: bool = True) -> Tuple[List[str], Dict[str, str]]:
        uid = self.uid(account)
        home = str(self.home(account))
        env = {
            "HOME": home, "USER": account, "LOGNAME": account, "SHELL": SHELL,
            "PATH": f"{home}/.local/bin:{SYSTEM_PATH}",
            "LANG": "C.UTF-8", "TERM": "xterm-256color",
            "XDG_RUNTIME_DIR": str(self.runtime_root / str(uid)),
        }
        display = self._display_name(account) if with_display else None
        if display:
            env["DISPLAY"] = display
            env["XAUTHORITY"] = f"{home}/.Xauthority"
        if with_display:
            # `B1751`: the account's own adb server and phone, for its shell.
            try:
                env.update(self.phone_env(account) or {})
            except Exception:  # noqa: BLE001 — a phone that cannot say is no phone
                pass
        # setpriv: a plain exec as the account with its groups (so the sudo
        # rule for `pantheon-agents` applies) — no PAM session, no shell in
        # between. Deliberately not `--no-new-privs`: that would break sudo.
        return ["setpriv", f"--reuid={uid}", f"--regid={uid}", "--init-groups", "--"], env

    @contextlib.contextmanager
    def acting_as(self, account: str) -> Iterator[None]:
        if self.sudo:
            yield  # root-equivalent by the admin's choice; the jail is lifted too
            return
        uid = self.uid(account)
        # `B1424`. An account the admin list names acts with the projects
        # group, which every person's folder is given to — so an admin's file
        # tools reach other people's projects. Only the daemon's file
        # operations: an admin's own commands keep their own groups, so the
        # pairing token (the same group) stays out of their shell's reach.
        gid = (self.projects_gid if account in self.admin_accounts
               and self.projects_gid is not None else uid)
        # `B2564`: and the group of each shared project they edit (an admin,
        # every one), which is what the project's folder is given to.
        groups = sorted(g for slug, g in self._shared_gids.items()
                        if account in self.admin_accounts
                        or account in self.shared_projects.get(slug, ()))
        self._acting.account = account
        try:
            with fs_identity(uid, gid, groups):
                yield
        finally:
            self._acting.account = None

    def owner_uid(self, account: str) -> Optional[int]:
        """`B2528` (`System.owner_uid`): the account's own uid."""
        return self.registry.get(account)

    def own(self, account: str, paths: Iterable[Path]) -> None:
        if getattr(self._acting, "account", None) == account:
            return  # made as the account already; a chown here could be raced
        uid = self.registry.get(account)
        if uid is None:
            return
        home = os.path.realpath(self.home(account))
        for p in paths:
            real = os.path.realpath(p)
            # With sudo on (the only way here) a file outside the home was
            # written as root on purpose, like `sudo tee`, and stays root's.
            if real == home or real.startswith(home + os.sep):
                try:
                    os.chown(p, uid, uid, follow_symlinks=False)
                except OSError as e:
                    # Said, not swallowed: the file stays root's, which the
                    # account (sudo is on to be here) can still fix itself.
                    logger.warning("could not give %s to %s: %s", p, account, e)

    #: Placement (the owner, 2026-11-17). Set on a VM backend's SHARED machine
    #: (`__main__.build`, from its app disk): several people have an account
    #: here and only Unix permissions keep them apart, so `sudo` is off and
    #: stays off — a `config` asking for it on writes it off, here as well as
    #: on the host that never asks (`vm.Fleet.ready`).
    sudo_locked_off = False

    def set_sudo(self, on: bool) -> None:
        on = bool(on)
        if on and self.sudo_locked_off:
            logger.warning("sudo stays off: this machine is shared by several people, and "
                           "with sudo one person's agent is root and reads every home")
            on = False
        write_sudoers(on, self.sudoers_path)
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self._settings_path()
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"sudo": on}, f)
        os.replace(tmp, path)
        self.sudo = on
        logger.info("sudo is now %s for workstation accounts", "on" if on else "off")

    # -- the network mode, for accounts (`P20-06`) ------------------------------
    #
    # Rules over the account uid range (`netrules.ruleset(uids=…)`) in this
    # machine's own namespace — written only when the daemon holds
    # CAP_NET_ADMIN, which the shipped container does not (the gate holds the
    # mode there, from outside). Where it does — a VM, another machine running
    # `--system ubuntu` — they hold while `sudo` is off: measured 2026-10-01,
    # an account was refused the LAN, and root deleted the table in one command.

    def _network_path(self) -> Path:
        return self.state_dir / "network.json"

    def _persisted_network(self, default: str) -> str:
        try:
            value = json.loads(self._network_path().read_text(encoding="utf-8")).get("network")
        except (OSError, ValueError, AttributeError):
            return default
        return value if value in P.NETWORK_MODES else default

    def can_hold_network(self) -> bool:
        from workstation import netrules
        return (netrules.capability(netrules.CAP_NET_ADMIN, "CapEff")
                and netrules.nft_path() is not None)

    def _hold_network(self, mode: str) -> None:
        """Write the accounts' rules for `mode` if this machine lets the daemon,
        and read back what the kernel then has. Nothing is written for `full`
        when nothing was held before, so a daemon that never narrowed the
        network never touches the machine's rules."""
        from workstation import netrules
        if not self.can_hold_network():
            self._network_in_force = None
            return
        if mode == "full" and self._network_in_force in (None, "full"):
            loaded = netrules.in_force(netrules.ACCOUNTS_TABLE)
            if loaded in (None, "full"):
                self._network_in_force = loaded
                return
        try:
            netrules.apply(netrules.ruleset(mode, table=netrules.ACCOUNTS_TABLE,
                                            uids=(UID_MIN, UID_MAX),
                                            resolvers=netrules.lan_resolvers()))
        except netrules.RulesError as e:
            logger.error("network mode %s not held for accounts: %s", mode, e)
        self._network_in_force = netrules.in_force(netrules.ACCOUNTS_TABLE)

    def set_network(self, mode: str) -> None:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self._network_path()
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"network": mode}, f)
        os.replace(tmp, path)
        self.network = mode
        self._hold_network(mode)

    # -- `B2791` ----------------------------------------------------------------

    def _closed_path(self) -> Path:
        return self.state_dir / "closed.json"

    def _hold_closed(self, closed: List[str]) -> None:
        """Refuse `closed` for the workstation's accounts, where this machine
        lets the daemon write rules; what the kernel then has is what is said."""
        from workstation import netrules
        self._closed_held = None
        if not self.can_hold_network():
            return
        try:
            netrules.apply(netrules.closed_ruleset(closed, uids=(UID_MIN, UID_MAX)))
        except netrules.RulesError as e:
            logger.error("out-of-band ranges not closed for accounts: %s", e)
            return
        self._closed_held = closed if netrules.closed_in_force(closed) else None

    def set_closed(self, closed: List[str]) -> None:
        self.state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        path = self._closed_path()
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(closed), encoding="utf-8")
        os.replace(tmp, path)
        self.closed = closed
        self._hold_closed(closed)

    def closed_report(self) -> Dict:
        held = self._closed_held
        return {"closed": held, "closed_by": "accounts" if held is not None else "none"}

    def network_report(self) -> Dict:
        out = super().network_report()
        if self._network_in_force is not None:
            from workstation import netrules
            out.update(network_in_force=self._network_in_force,
                       network_enforcement="accounts",
                       # `B1021`: what its rules have refused, for the host to
                       # compare either side of a command.
                       network_refused=netrules.refused(netrules.ACCOUNTS_TABLE))
        return out

    def screen(self, account: str) -> Screen:
        self.uid(account)
        # setdefault, not check-then-set: two first requests at once (a
        # screenshot and an `ensure`) must share one display, never start two.
        # Making an XDisplay starts nothing, so the loser's costs nothing.
        return self._displays.setdefault(account, XDisplay(self, account))

    def browser_display(self, account: str) -> XDisplay:
        """`D-2026-11-01-01`. The account's browser screen, made on first ask
        and started by the browser that runs on it (`workstation/browser.py`)
        — never by `wake`: a person who never opens the browser has none."""
        self.uid(account)
        return self._browser_displays.setdefault(account, XDisplay(self, account, role="browser"))

    def phone_display(self, account: str) -> XDisplay:
        """`B1751`. The account's phone screen, made on first ask and started
        by the phone that shows on it (`workstation/phone.py`) — never by
        `wake`: a person who never turns their phone on has none."""
        self.uid(account)
        return self._phone_displays.setdefault(account, XDisplay(self, account, role="phone"))

    # -- helpers ----------------------------------------------------------------

    def runtime_dir(self, account: str) -> Path:
        uid = self.uid(account)
        path = self.runtime_root / str(uid)
        path.mkdir(mode=0o700, exist_ok=True)
        os.chown(path, uid, uid, follow_symlinks=False)
        os.chmod(path, 0o700)
        return path

    def _display_name(self, account: str) -> Optional[str]:
        display = self._displays.get(account)
        return display.name if display else None

    def _unix_account(self, account: str, uid: int) -> None:
        try:
            existing = pwd.getpwnam(account)
        except KeyError:
            existing = None
        if existing is not None:
            if existing.pw_uid != uid:
                raise WorkstationError("unavailable", f"{account} exists with a different number "
                                                      "than its home; nothing was changed.")
            return
        try:
            grp.getgrnam(account)
        except KeyError:
            _run_root(["groupadd", "-g", str(uid), account])
        _run_root(["useradd", "-u", str(uid), "-g", str(uid), "-G", AGENTS_GROUP, "-M",
                   "-d", str(self.home(account)), "-s", SHELL, "-c", "Pantheon workstation",
                   account])

    def _fill_home(self, home: Path, uid: int, *, source: Optional[Path] = None) -> None:
        if source is not None:
            # `B1733`. Links as links, as it was saved; owned by the account
            # below, whoever owned what was copied.
            shutil.copytree(source, home, symlinks=True)
        elif self.skeleton.is_dir():
            shutil.copytree(self.skeleton, home, symlinks=True)
        else:
            home.mkdir(parents=True)
        # Root made it, from the image's own skeleton, before the account has
        # a process that could race the walk.
        for root, dirs, files in os.walk(home):
            for name in dirs + files:
                os.chown(os.path.join(root, name), uid, uid, follow_symlinks=False)
        os.chown(home, uid, uid)
        os.chmod(home, 0o700)


def _run_root(argv: List[str]) -> None:
    done = subprocess.run(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    if done.returncode != 0:
        why = done.stderr.decode("utf-8", "replace").strip()
        raise WorkstationError("unavailable", f"{argv[0]} failed: {why or done.returncode}.")


__all__ = ["AGENTS_GID", "AGENTS_GROUP", "AccountRegistry", "UID_MAX", "UID_MIN",
           "UbuntuSystem", "XDisplay", "fs_identity", "kill_processes", "read_display_number",
           "sudoers_text", "write_sudoers", "xauthority_entry", "xdotool_argv",
           # `D-2026-10-31-01`, added.
           "DESKTOP_KIND", "DESKTOP_ROOT", "DesktopLogins", "KASMVNC_SERVER", "free_port",
           "kasmvnc_argv", "sha256_crypt", "xvfb_argv",
           # `D-2026-10-31-02`, added.
           "DESKTOP_SETTINGS", "FALLBACK_WM", "XFCE_ENV", "XFCE_SESSION", "copy_missing",
           "desktop_session",
           # `B1721`, added.
           "RETIRED_HOME_FILES",
           # `D-2026-11-01-01`, added.
           "DISPLAY_ROLES"]
