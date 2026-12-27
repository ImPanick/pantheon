# SPDX-License-Identifier: AGPL-3.0-or-later
"""The daemon inside a workstation — `P20-01`, `D-2026-09-30-03`.

It answers `workstation/protocol.py` and nothing else. Standard library only,
nothing imported from Pantheon (`netagent`'s rule, and a test enforces it for
this package too): the same file runs in the container image, in a VM, or on
any machine an admin points Pantheon at.

**WHAT IT IS FOR, AND WHAT IT IS NOT.** It runs what it is given, as the
account it is given, in that account's home and on that account's display. It
does not judge commands — an agent that may use a shell may use a shell, and a
filter here would be a list of the attacks somebody thought of. Its job is the
boundary around the command: the token, the account name, the home jail, the
byte bounds, the timeout, and who holds the mouse.

**TWO LAYERS.** The HTTP layer here (routes, token, bounds, jail, exec,
files, control) is the same for every backend. What differs — how an account
is made, how a command runs *as* it, where its screen is — is a `System`:

  * `SingleUserSystem` (here): every account is a directory under one root and
    every command runs as the daemon's own user. What a remote machine runs
    when its operator does not want accounts made on it, and what the tests
    drive, so the tests exercise this file and not a copy of it.
  * `UbuntuSystem` (`workstation/ubuntu.py`, `P20-01`): a Unix account per
    person, an X display per person, `sudo` as a switch.

**EVERY FILE OPERATION HAPPENS INSIDE `System.acting_as`** (`P20-01`). On a
backend whose daemon is root, that is the account's own filesystem identity:
`resolve` checks a path once, and a root daemon that then opens it can be led
out of the home by a directory swapped for a symlink in between. Acting as the
account, the kernel checks every open as the account, so a race wins nothing.

A screen is its own small interface (`grab`, `send`) so a system without one
answers `unavailable` with a sentence rather than a stack trace.
"""
from __future__ import annotations

import base64
import collections
import contextlib
import hashlib
import hmac
import json
import logging
import math
import os
import re
import secrets
import select
import shutil
import signal
import socket
import ssl
import subprocess
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qs, urlsplit

from workstation import protocol as P

logger = logging.getLogger("pantheon.workstation")

# The daemon's version is its protocol's (`netagent`'s precedent: one integer).
# A dotted string here was a third application version beside Pantheon's two
# (`tests/test_one_version_string.py`), for a file that changes when the wire does.
VERSION = P.PROTOCOL_VERSION
# `B974`. How long a frame's mark is believed without a grab. The DAMAGE
# answer is exact by the X protocol (`workstation/xdamage.py`); this bounds
# what a miss nobody has thought of could cost a person watching — one grab
# every ten seconds of a still screen, against one every ~300 ms before.
FRAME_TRUST_S = 10.0
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,127}$")
# xdotool key syntax: names joined by `+`, several combos separated by spaces.
_KEYS_RE = re.compile(r"^[A-Za-z0-9_+\-]{1,64}( [A-Za-z0-9_+\-]{1,64}){0,15}$")
_ROUTE_RE = re.compile(r"^/v1/users/(?P<account>[^/]+)/(?P<rest>[a-z/-]+)$")  # `B1733`: and `-`
_ACCOUNT_PATH_RE = re.compile(r"^/v1/users/(?P<account>[^/]+)$")  # `B959`, `P20-07`
_OWN_IMAGE_PATH_RE = re.compile(r"^/v1/own-images/(?P<image>[^/]+)$")  # own images, added
#: How long an image upload may go without a byte before it is given up.
OWN_IMAGE_IDLE_S = 300.0


class WorkstationError(Exception):
    """An answer the caller should read: a protocol error code and a sentence."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code if code in P.ERRORS else "internal"
        self.message = message


# ── tokens ────────────────────────────────────────────────────────────────────

def mint_token() -> str:
    return P.TOKEN_PREFIX + secrets.token_urlsafe(P.TOKEN_ENTROPY_BYTES)


def load_or_create_token(pairing_dir: Optional[Path], *, env: Optional[str] = P.TOKEN_ENV) -> str:
    """The token this daemon checks: the environment's if set, else the one in
    the pairing volume, else a new one written there for Pantheon to read.

    The raw value is in the file, not a hash, and that is the design rather
    than a lapse: zero-config pairing means Pantheon reads it from a volume
    that only the two services mount. A remote daemon has no such volume, so
    its operator sets `PANTHEON_WORKSTATION_TOKEN` on both sides.

    `env=None` (`P20-06`, added): no variable is consulted. The network gate
    passes it, because a token the workstation's own environment could name
    is one the workstation's root could know.
    """
    from_env = (os.environ.get(env) or "").strip() if env else ""
    if from_env:
        return from_env
    if pairing_dir is None:
        raise WorkstationError("unavailable", "No token: set PANTHEON_WORKSTATION_TOKEN "
                                              "or give the daemon a pairing directory.")
    path = Path(pairing_dir) / P.TOKEN_FILENAME
    try:
        existing = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        existing = ""
    if existing:
        return existing
    Path(pairing_dir).mkdir(parents=True, exist_ok=True)
    token = mint_token()
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o640)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(token + "\n")
    os.replace(tmp, path)
    return token


def bearer(header: str) -> str:
    scheme, _, value = (header or "").partition(" ")
    return value.strip() if scheme.lower() == "bearer" else ""


# ── screens ───────────────────────────────────────────────────────────────────

class Screen:
    """A display: `grab` a picture of it, `send` it one validated action."""

    width = P.SCREEN_WIDTH
    height = P.SCREEN_HEIGHT

    def grab(self, fmt: str) -> Tuple[bytes, str]:  # pragma: no cover - interface
        raise NotImplementedError

    def send(self, action: Dict) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    # -- `B974`, added: is the screen still the last frame? ----------------
    # A screen that can tell cheaply (the Ubuntu display, through the X
    # server's DAMAGE extension — `workstation/xdamage.py`) returns a mark
    # before a grab and keeps it after; one that cannot says None and False
    # here, and every conditional screenshot grabs, as before `B974`.

    def mark(self) -> object:
        """Just before a grab: something `unchanged` can be asked about, or
        None when this screen cannot tell."""
        return None

    def settle(self, mark: object) -> object:
        """Just after the grab: the mark, if the frame just taken is the
        screen it describes; None if anything moved meanwhile."""
        return None

    def unchanged(self, mark: object) -> bool:
        """Whether the screen is still the frame taken at `mark`."""
        return False

    # -- `D-2026-10-31-01`, added: the live desktop ------------------------
    # A screen that streams itself (the Ubuntu display under KasmVNC) names
    # its kind, gives a viewer's way in, and is told who drives; one that
    # cannot says None, and the caller shows screenshots.

    desktop_kind: Optional[str] = None

    @property
    def desktop_why(self) -> str:
        return "This screen has no live desktop; it is shown as pictures."

    def desktop(self, viewer: str) -> Tuple[int, str]:
        """`(port, Authorization)`: where on 127.0.0.1 this screen's stream
        is, and the header that logs `viewer` in there."""
        raise WorkstationError("unavailable", self.desktop_why)

    def set_driver(self, person: bool) -> None:
        """Whether the person's viewer may drive (they hold the display)."""

    def restart(self) -> None:
        """`ROUTES["restart"]`: start this display again from nothing — its
        server and its desktop session. A screen with neither has nothing to
        start again."""

    # -- `G2` (`D-2026-11-01-04`), added: what on the screen can be clicked --

    def marks(self) -> Dict:
        """`ROUTES["marks"]`'s answer for this screen: its controls, read from
        the desktop's accessibility tree. A screen that cannot read one says
        why, and the caller reads the picture instead (`src/screen_marks.py`)."""
        raise WorkstationError("unavailable", "This screen cannot read what is on it; its "
                                              "picture is all there is.")


class NoScreen(Screen):
    """What a system without a display answers. Said, never faked."""

    def __init__(self, why: str):
        self.why = why

    def grab(self, fmt: str) -> Tuple[bytes, str]:
        raise WorkstationError("unavailable", self.why)

    def send(self, action: Dict) -> None:
        raise WorkstationError("unavailable", self.why)


# ── `B1733` · a starting point of the person's own ───────────────────────────
#
# `D-2026-11-01-02`. The owner: *"sandboxed and can be reset to zero again
# (pre-configured like a golden image)"*. A person sets their workstation up
# — the apps they want, signed in where they want — and saves it; `reset` then
# puts that back instead of the image's own clean start. Kept by the daemon,
# root's, beside the homes and never in one, so nothing the agent runs as the
# account can read or change what it will be reset to.

#: When it was saved, in epoch seconds — beside the copy, in the same folder.
STARTING_POINT_STAMP = "saved-at"
#: What a home's copy leaves out: caches rebuild themselves, and copying a
#: browser's cache doubles the copy for nothing.
STARTING_POINT_SKIP = frozenset({".cache"})
#: And, anywhere in it, the locks a running program holds: restored, they
#: would say a program is running that is not (Firefox's `.parentlock`, and
#: its `lock` link, below).
STARTING_POINT_LOCKS = frozenset({".parentlock", "SingletonLock", "SingletonSocket",
                                  "SingletonCookie"})


def _snapshot_ignore(top: Path):
    """`shutil.copytree`'s `ignore` for a home: its top-level caches, and
    anything that is not a file, a folder or a link (a socket, a pipe, a
    device) — those cannot be copied and mean nothing once copied."""
    import stat as _stat

    def ignore(folder: str, names: List[str]) -> List[str]:
        out = []
        here = Path(folder)
        for name in names:
            if (here == top and name in STARTING_POINT_SKIP) or name in STARTING_POINT_LOCKS:
                out.append(name)
                continue
            try:
                mode = os.lstat(here / name).st_mode
            except OSError:
                out.append(name)  # gone already: nothing to copy
                continue
            if not (_stat.S_ISREG(mode) or _stat.S_ISDIR(mode) or _stat.S_ISLNK(mode)):
                out.append(name)
            elif name == "lock" and _stat.S_ISLNK(mode):
                out.append(name)  # Firefox's profile lock: a running copy's, not the restored one's
        return out
    return ignore


def _copy_quietly(src: str, dst: str) -> None:
    """A file that went away between the listing and the copy (a running
    program's temporary file) is not part of the starting point."""
    try:
        shutil.copy2(src, dst, follow_symlinks=False)
    except FileNotFoundError:
        pass


def snapshot_tree(source: Path, dest: Path) -> int:
    """Copy `source` to `dest` (which must not exist) as a starting point:
    links as links, never followed, so a link in a home that points at a
    root-owned file copies the link and not the file. Answers how many
    entries could not be copied — a home that is in use changes while it is
    copied — after logging them."""
    try:
        shutil.copytree(source, dest, symlinks=True, ignore=_snapshot_ignore(source),
                        copy_function=_copy_quietly)
    except shutil.Error as e:
        skipped = e.args[0] if e.args and isinstance(e.args[0], list) else []
        logger.warning("%d entr(y/ies) of %s were not copied into its starting point",
                       len(skipped), source)
        return len(skipped)
    return 0


def replace_folder(new: Path, final: Path) -> None:
    """Put the folder `new` where `final` is, as one rename where the old one
    is moved aside first — a reader never finds half of either."""
    old = final.with_name(f".{final.name}.old")
    shutil.rmtree(old, ignore_errors=True)
    if final.exists():
        os.replace(final, old)
    os.replace(new, final)
    shutil.rmtree(old, ignore_errors=True)


def read_stamp(folder: Path) -> Optional[float]:
    try:
        at = float((folder / STARTING_POINT_STAMP).read_text(encoding="utf-8").strip())
    except (OSError, ValueError):
        return None
    return at if math.isfinite(at) else None


def write_stamp(folder: Path, at: float) -> None:
    (folder / STARTING_POINT_STAMP).write_text(f"{at:.3f}\n", encoding="utf-8")


# ── systems ───────────────────────────────────────────────────────────────────

# Said when a size is sent to a workstation that has no machines of its own.
MEMORY_NOT_HERE = ("This workstation runs on its host's own memory: only the VM workstation, "
                   "which gives each person a machine of their own, has a memory size to set.")
CPUS_NOT_HERE = ("This workstation runs on its host's own processors: only the VM workstation, "
                 "which gives each person a machine of their own, has processors to set.")
PLACEMENT_NOT_HERE = ("This workstation is one system for everyone on it: only the VM "
                      "workstation can give a person a machine of their own or a place on a "
                      "shared one.")
NO_POWER_SWITCH = ("This workstation shares one computer with other people, so it has no power switch "
                   "of its own. Its desktop can be restarted, which leaves everyone else's alone.")
POWER_HELD_BY_PERSON = ("A person has taken over this workstation's screen, so it isn't turned off or "
                        "restarted under them. Wait for them to hand it back, or ask them.")
POWER_STILL_WORKING = ("A command is still running in this workstation, so it wasn't turned off or "
                       "restarted. Wait for it to finish, or stop it first.")
OWN_IMAGES_NOT_HERE = ("This workstation runs one system it was built with: only the VM "
                       "workstation can boot an image an admin gives it.")


def check_shared_projects(value: object) -> Dict[str, List[str]]:
    """`B2564`. `config`'s `shared_projects`, checked: `{slug: [account, ...]}`."""
    words = "“shared_projects” is {project folder: [workstation account, ...]}."
    if not isinstance(value, dict) or len(value) > P.SHARED_PROJECTS_MAX:
        raise WorkstationError("bad_request", words)
    out: Dict[str, List[str]] = {}
    for slug, accounts in value.items():
        if (not isinstance(slug, str) or not P.SHARED_PROJECT_RE.match(slug)
                or not isinstance(accounts, list) or len(accounts) > P.SHARED_EDITORS_MAX
                or not all(isinstance(a, str) and P.ACCOUNT_RE.match(a) for a in accounts)):
            raise WorkstationError("bad_request", words)
        out[slug] = list(dict.fromkeys(accounts))
    return out


def check_placement(value: object) -> Tuple[str, Dict[str, str]]:
    """`config`'s `placement`, checked: `(default, {account: placement})`, or
    `400` with a sentence (`protocol.ROUTES["config"]`)."""
    words = (f"“placement” is {{\"default\": one of {', '.join(P.PLACEMENTS)}, "
             f"\"people\": {{account: one of {', '.join(P.PLACEMENTS)}}}}}.")
    if not isinstance(value, dict) or set(value) - {"default", "people"}:
        raise WorkstationError("bad_request", words)
    default = value.get("default", P.DEFAULT_PLACEMENT)
    people = value.get("people", {})
    if default not in P.PLACEMENTS or not isinstance(people, dict) \
            or len(people) > P.MAX_PLACEMENT_PEOPLE:
        raise WorkstationError("bad_request", words)
    for account, where in people.items():
        if not isinstance(account, str) or not P.ACCOUNT_RE.match(account) \
                or where not in P.PLACEMENTS:
            raise WorkstationError("bad_request", words)
    return default, dict(people)


class System:
    """How accounts, commands and screens work on one backend."""

    #: `B1733`. What a starting point holds on this backend
    #: (`P.STARTING_POINT_SCOPES`): the home, unless the backend says more.
    starting_point_scope = "home"

    backend = "remote"
    network = "full"

    def __init__(self) -> None:
        self.sudo = False
        # `B1417`. Directories the jail admits beside each account's home. The
        # projects folder, when it is mounted; empty otherwise. Read at resolve
        # time and admitted only while each is a real directory.
        self.shared_roots: List[Path] = []
        # `B1424`. Each person works in their own folder under a shared root,
        # never in the root itself. These accounts — the ones Pantheon's admin
        # list names, pushed with `config` — are admitted to all of it.
        self.admin_accounts: frozenset = frozenset()
        # The group a person's projects folder is given to (`--pairing-group`:
        # the group Pantheon itself runs as), so Pantheon can read and write
        # what each person builds and nobody else in the workstation can.
        self.projects_gid: Optional[int] = None
        # `B2564`. Every shared Code project here and the accounts that edit
        # it (`protocol.SHARED_PROJECTS_DIR`), pushed with `config`.
        self.shared_projects: Dict[str, Tuple[str, ...]] = {}

    def set_admins(self, accounts: Iterable[str]) -> None:
        self.admin_accounts = frozenset(accounts)

    def set_shared_projects(self, projects: Dict[str, Iterable[str]]) -> None:
        """`B2564`. The whole map, then each folder made ready."""
        self.shared_projects = {slug: tuple(dict.fromkeys(accounts))
                                for slug, accounts in projects.items()}
        self.make_shared_dirs()

    def shared_root(self) -> Optional[Path]:
        """`B2564`. The folder every shared project is in, under the projects
        root — or None with nothing mounted, or when it is a link."""
        root = self.projects_root()
        if not root.is_dir():
            return None
        folder = root / P.SHARED_PROJECTS_DIR
        return None if folder.is_symlink() else folder

    def shared_dirs(self, account: str) -> List[Path]:
        """`B2564`. The shared projects this account edits, each while it is a
        real directory: never a link, which would admit wherever it points."""
        root = self.shared_root()
        if root is None or not root.is_dir():
            return []
        out = []
        for slug, accounts in sorted(self.shared_projects.items()):
            folder = root / slug
            if account in accounts and folder.is_dir() and not folder.is_symlink():
                out.append(Path(os.path.realpath(folder)))
        return out

    def make_shared_dirs(self) -> None:
        """`B2564`. The shared root and each project's folder, made once
        (`UbuntuSystem` overrides this with the groups and the ownership)."""
        root = self.shared_root()
        if root is None:
            return
        try:
            root.mkdir(exist_ok=True)
            for slug in self.shared_projects:
                folder = root / slug
                if not os.path.lexists(folder):
                    folder.mkdir()
        except OSError as e:
            logger.warning("shared projects folder %s not made: %s", root, e)

    def project_dirs(self, account: str) -> List[Path]:
        """`B1424`. The account's own folder under each shared root that is
        mounted. A folder that is a symlink is not the account's folder — it
        points somewhere, and admitting it would admit wherever that is."""
        name = P.project_folder_of(account)
        out = []
        for root in self.shared_roots:
            root = Path(root)
            if not root.is_dir():
                continue
            folder = Path(os.path.realpath(root)) / name
            if folder.is_dir() and not folder.is_symlink():
                out.append(folder)
        return out

    def make_project_dirs(self, account: str) -> List[Path]:
        """Make the account's folder under each mounted shared root, once; give
        it to the account (`UbuntuSystem` overrides this with the ownership)."""
        name = P.project_folder_of(account)
        for root in self.shared_roots:
            root = Path(root)
            if root.is_dir():
                folder = Path(os.path.realpath(root)) / name
                if not os.path.lexists(folder):
                    try:
                        folder.mkdir()
                    except OSError as e:
                        logger.warning("projects folder %s not made: %s", folder, e)
        return self.project_dirs(account)

    def projects_root(self) -> Path:
        """`B1642`/`B1643`. Where each person's projects folder is: under the
        first shared root that is mounted, else where the first would be (or
        `P.PROJECTS_DIR` with none configured). Reported by `settings`, so
        Pantheon names a person's folder as this machine does."""
        roots = list(self.shared_roots) or [Path(P.PROJECTS_DIR)]
        there = [r for r in roots if Path(r).is_dir()]
        return Path(os.path.realpath((there or roots)[0]))

    def project_dir_named(self, account: str) -> Path:
        """`B1643`. The account's projects folder, by name — whether or not it
        is there. Named, never made: with nothing mounted there is nowhere to
        make it."""
        return self.projects_root() / P.project_folder_of(account)

    def projects_env(self, account: str) -> Path:
        """`B1684`. The folder every command this account runs is given as
        `$PANTHEON_PROJECTS` (`_exec_prepare`): its own folder under the first
        shared root that holds one (`project_dirs`), else where it would be
        (`B1643`). One rule, so what `account` reports is what a command gets
        — which is not always `projects_root`'s folder: with several roots,
        the first may not hold the account's folder (a symlink there is not
        its folder) while a later one does, and Pantheon cannot see which."""
        projects = self.project_dirs(account)
        return projects[0] if projects else self.project_dir_named(account)

    def ensure(self, account: str) -> Dict:  # pragma: no cover - interface
        raise NotImplementedError

    def reset(self, account: str) -> None:  # pragma: no cover - interface
        raise NotImplementedError

    # -- `B1733`: a starting point ------------------------------------------------

    def starting_points_dir(self) -> Optional[Path]:
        """Where this backend keeps starting points — root's, beside the
        homes — or None for one that keeps none."""
        return None

    def starting_point_of(self, account: str) -> Optional[Path]:
        """This account's starting point folder, whether or not one is saved."""
        root = self.starting_points_dir()
        return root / account if root is not None else None

    def starting_home(self, account: str) -> Optional[Path]:
        """The saved copy of the home that `reset` fills the home from, or
        None: the image's own clean start."""
        folder = self.starting_point_of(account)
        if folder is None or read_stamp(folder) is None:
            return None
        home = folder / "home"
        return home if home.is_dir() and not home.is_symlink() else None

    def starting_point(self, account: str) -> Dict:
        folder = self.starting_point_of(account)
        at = read_stamp(folder) if folder is not None else None
        return {"account": account, "saved": at is not None, "at": at,
                "scope": self.starting_point_scope}

    def save_starting_point(self, account: str) -> Dict:
        """The home as it is now, as this account's starting point."""
        root = self.starting_points_dir()
        if root is None:
            raise WorkstationError("unavailable", "This workstation keeps no starting point.")
        home = self.home(account)
        if not home.is_dir() or home.is_symlink():
            raise WorkstationError("not_found", "There is nothing to save yet: your workstation "
                                                "is made the first time you or your agent use it.")
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(root, 0o700)
        work = root / f".{account}.new"
        shutil.rmtree(work, ignore_errors=True)
        work.mkdir(mode=0o700)
        try:
            skipped = snapshot_tree(home, work / "home")
            write_stamp(work, time.time())
            replace_folder(work, root / account)
        except OSError as e:
            shutil.rmtree(work, ignore_errors=True)
            raise WorkstationError("unavailable", f"The starting point could not be saved: {e}.")
        logger.info("saved %s's home as its starting point (%d entr(y/ies) skipped)",
                    account, skipped)
        return self.starting_point(account)

    def forget_starting_point(self, account: str) -> Dict:
        folder = self.starting_point_of(account)
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)
        return self.starting_point(account)

    def home(self, account: str) -> Path:  # pragma: no cover - interface
        raise NotImplementedError

    def accounts(self) -> List[str]:  # pragma: no cover - interface
        raise NotImplementedError

    def run_as(self, account: str) -> Tuple[List[str], Dict[str, str]]:
        """`(argv prefix, base environment)` for a command run as `account`."""
        raise NotImplementedError  # pragma: no cover - interface

    def own(self, account: str, paths: Iterable[Path]) -> None:
        """Give paths the daemon created to the account (a no-op for one user)."""

    def owner_uid(self, account: str) -> Optional[int]:
        """`B2528`. The uid a file the daemon writes for `account` should have,
        or None where there is no other owner to be (one user: the daemon is
        it)."""
        return None

    def acting_as(self, account: str):
        """A context in which the daemon's file operations are the account's
        (module docstring). One user: the daemon already is it."""
        return contextlib.nullcontext()

    def wake(self, account: str) -> Optional[str]:
        """Bring up what the account's session has beyond its home — its
        display — and name it. Called by `ensure`, not by every command, so a
        person who only uses the shell does not pay for a desktop. A failure
        here is reported by the screen when it is used, never by `ensure`: a
        broken display must not take the shell down with it."""
        return None

    def set_sudo(self, on: bool) -> None:
        self.sudo = bool(on)

    # -- the memory a machine is given ---------------------------------------
    # Only the VM backend has machines of its own to size (`vm.Fleet`); every
    # other system reports nothing and refuses a size (`Workstation.config`).

    def memory_report(self) -> Dict:
        return {}

    def set_memory(self, choice: Optional[int]) -> None:
        raise WorkstationError("bad_request", MEMORY_NOT_HERE)

    # -- the processors each machine is given ----------------------------------
    # Likewise only the VM backend's (`vm.Fleet`): the pool an admin makes
    # available, and each person's own count inside it (`ROUTES["cpus"]`).

    def cpus_report(self) -> Dict:
        return {}

    def set_cpus_max(self, choice: Optional[int]) -> None:
        raise WorkstationError("bad_request", CPUS_NOT_HERE)

    def machine_cpus(self, account: str, body: Dict) -> Dict:
        raise WorkstationError("bad_request", CPUS_NOT_HERE)

    # -- placement (the owner, 2026-11-17) --------------------------------------
    # Only the VM backend has machines to place people on (`vm.Fleet`): a
    # machine of their own, or an account on the one they share.

    def placement_report(self) -> Dict:
        return {}

    def set_placement(self, default: str, people: Dict[str, str]) -> None:
        raise WorkstationError("bad_request", PLACEMENT_NOT_HERE)

    # -- own images (the owner, 2026-12-10) -------------------------------------
    # Only the VM backend boots an admin's image as a person's machine
    # (`vm.Fleet`, `workstation/own_images.py`); every other system reports
    # nothing and refuses the field (`Workstation.config`).

    def own_images_report(self) -> Dict:
        return {}

    def set_own_images(self, people: Dict[str, str]) -> None:
        raise WorkstationError("bad_request", OWN_IMAGES_NOT_HERE)

    # -- the network mode (`P20-06`) -----------------------------------------
    # The base enforces nothing and says so; `UbuntuSystem` holds the mode for
    # its accounts when it has CAP_NET_ADMIN. A gate answers for itself.

    def set_network(self, mode: str) -> None:
        """Record the admin's mode (validated by `Workstation.config`)."""
        self.network = mode

    def network_report(self) -> Dict:
        """What this daemon holds, in `protocol.ROUTES["health"]`'s words."""
        from workstation import netrules
        return {"network_in_force": None, "network_enforcement": "none",
                "root_can_change_network": netrules.capability(netrules.CAP_NET_ADMIN, "CapBnd")}

    # -- `B2791`: ranges refused in every mode. The base holds none of them.

    def set_closed(self, closed: List[str]) -> None:
        self.closed = closed

    def closed_report(self) -> Dict:
        return {"closed": None, "closed_by": "none"}

    def screen(self, account: str) -> Screen:
        return NoScreen("This workstation has no display.")

    def browser_display(self, account: str) -> Optional[Screen]:
        """`D-2026-11-01-01`. The account's browser screen — a display of its
        own that its Firefox runs on and that streams like the desktop — or
        None where this system has none, and the browser runs headless."""
        return None

    # -- `P20-07`, added ----------------------------------------------------------

    def has_home(self, account: str) -> bool:
        """Whether the account's home is there — looked at, never made
        (`B959`). Every system keeps homes at `home(account)`, so one answer
        serves them all; a home that is a symlink is not counted, because
        `ensure` would not have made one (`reset` replaces it)."""
        home = self.home(account)
        return home.is_dir() and not home.is_symlink()

    # -- `B984`, added: the clock ----------------------------------------------

    def clock_now(self) -> float:
        return time.time()

    def step_clock(self, seconds: float) -> None:
        """Step this machine's clock — only on a VM backend's machine, whose
        host keeps it to its own time (`workstation/vm.py`). A container
        shares its host's clock and may not set it; a machine an admin pointed
        Pantheon at keeps its own, and the token is not a licence to move it."""
        if self.backend != "vm":
            raise WorkstationError("unavailable", "This workstation keeps its own clock: only "
                                                  "the VM backend's machines are set from "
                                                  "their host.")
        try:
            time.clock_settime(time.CLOCK_REALTIME,
                               time.clock_gettime(time.CLOCK_REALTIME) + seconds)
        except OSError as e:
            raise WorkstationError("unavailable", f"This machine's clock could not be set: "
                                                  f"{e.strerror or e}.")

    def os_release(self) -> Dict:
        """`B1747`: `health`'s `system` — which system this machine is
        (`machine.os_release`). Read once, like `machine`."""
        cached = getattr(self, "_os_release", None)
        if cached is None:
            from workstation import machine as _machine
            cached = self._os_release = _machine.os_release()
        return dict(cached)

    def machine(self) -> Dict:
        """`health`'s `machine` object (`protocol.ACCELS`). Looked up once:
        what a machine runs on does not change while the daemon runs."""
        cached = getattr(self, "_machine_facts", None)
        if cached is None:
            from workstation import machine as _machine
            cached = self._machine_facts = _machine.facts()
        return dict(cached)


class SingleUserSystem(System):
    """Every account is a directory under `root`; every command runs as the
    daemon's own user with `HOME` set to it. No accounts are made on the
    machine, so there is no `sudo` to grant — the switch only lifts the jail."""

    backend = "remote"

    def __init__(self, root: Path, *, screen_factory: Optional[Callable[[str], Screen]] = None,
                 skeleton: Optional[Path] = None, backend: str = "remote",
                 network: str = "full") -> None:
        super().__init__()
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        self.skeleton = Path(skeleton) if skeleton else None
        self._screen_factory = screen_factory
        self._screens: Dict[str, Screen] = {}
        self.backend = backend if backend in P.BACKENDS else "remote"
        self.network = network if network in P.NETWORK_MODES else "full"

    def home(self, account: str) -> Path:
        return self.root / account

    def accounts(self) -> List[str]:
        return sorted(p.name for p in self.root.iterdir() if P.ACCOUNT_RE.match(p.name))

    def ensure(self, account: str) -> Dict:
        home = self.home(account)
        created = not home.exists()
        if created:
            if self.skeleton and self.skeleton.is_dir():
                shutil.copytree(self.skeleton, home, symlinks=True)
            else:
                home.mkdir(parents=True)
        return {"home": str(home), "display": None, "created": created}

    def starting_points_dir(self) -> Optional[Path]:
        # `B1733`. A dot-name, so `accounts` never lists it.
        return self.root / ".pantheon-starting-points"

    def reset(self, account: str) -> None:
        home = self.home(account)
        if home.exists():
            shutil.rmtree(home)
        self._screens.pop(account, None)
        start = self.starting_home(account)   # `B1733`
        if start is not None:
            shutil.copytree(start, home, symlinks=True)
        self.ensure(account)

    def run_as(self, account: str) -> Tuple[List[str], Dict[str, str]]:
        home = str(self.home(account))
        env = {
            "HOME": home,
            "USER": account,
            "LOGNAME": account,
            "PATH": os.environ.get("PATH", "/usr/local/bin:/usr/bin:/bin"),
            "LANG": "C.UTF-8",
            "TERM": "xterm-256color",
        }
        return [], env

    def screen(self, account: str) -> Screen:
        if self._screen_factory is None:
            return NoScreen("This workstation has no display: it runs commands and files only.")
        if account not in self._screens:
            self._screens[account] = self._screen_factory(account)
        return self._screens[account]


# ── the parts every backend shares ────────────────────────────────────────────

class _Tail:
    """The last `limit` bytes of a stream, and whether anything was dropped."""

    def __init__(self, limit: int):
        self.limit = limit
        self.chunks: collections.deque = collections.deque()
        self.size = 0
        self.truncated = False

    def add(self, data: bytes) -> None:
        self.chunks.append(data)
        self.size += len(data)
        while self.size > self.limit and self.chunks:
            extra = self.size - self.limit
            head = self.chunks[0]
            if len(head) <= extra:
                self.chunks.popleft()
                self.size -= len(head)
            else:
                self.chunks[0] = head[extra:]
                self.size -= extra
            self.truncated = True

    def text(self) -> str:
        return b"".join(self.chunks).decode("utf-8", errors="replace")


class Workstation:
    """The protocol's behaviour, independent of HTTP, so tests can call it and
    the handler stays a thin translation."""

    def __init__(self, system: System, token: str):
        self.system = system
        self.token = token
        self._holders: Dict[str, Dict] = {}
        self._working: Dict[str, int] = {}   # commands in flight, for `power`
        self._lock = threading.Lock()
        # `B974`: per account, the last frame taken — its mark, when, its
        # format and its digest.
        self._frames: Dict[str, Dict] = {}
        # `P25-05`: each account's browser, started on first use.
        from workstation.browser import Browsers
        self.browsers = Browsers(system)
        # `P27-04`. Each account's mapped names and pinned certificates.
        self._names: Dict[str, Any] = {}
        self.browsers.names_of = lambda account: self._names.get(account)
        # `B1751`: each account's phone, started only when asked for; its adb
        # reaches the account's own shell through `run_as`.
        from workstation.phone import Phones
        self.phones = Phones(system)
        if hasattr(system, "phone_env"):
            system.phone_env = self.phones.env_of
        # `code-ide` P1: each account's terminals and language servers, and
        # the folders its editor watches (`code_procs`, `code_watch`).
        from workstation.code_procs import Procs
        from workstation.code_watch import Watches
        self.procs = Procs(self._proc_prepare)
        self.watches = Watches()
        # `B1661`. Which run of the daemon this is, new at every start, so a
        # caller that remembers what a daemon said (an account's home) can
        # tell this one from another started later at the same address.
        self.run = secrets.token_hex(8)

    # -- auth and accounts ------------------------------------------------------

    def authorised(self, header: str) -> bool:
        raw = bearer(header)
        return bool(raw) and hmac.compare_digest(raw.encode(), self.token.encode())

    @staticmethod
    def check_account(account: str) -> str:
        if not P.ACCOUNT_RE.match(account or ""):
            raise WorkstationError("bad_request", f"“{account}” is not a workstation account.")
        return account

    def health(self, authorised: bool) -> Dict:
        out = {"ok": True, "agent": P.AGENT_NAME, "protocol": P.PROTOCOL_VERSION,
               "backend": self.system.backend, "version": VERSION}
        if authorised:
            out.update(self.settings())
            out["accounts"] = len(self.system.accounts())
            out["machine"] = self.system.machine()  # `P20-07`
            out["system"] = self.system.os_release()  # `B1747`
            out["run"] = self.run  # `B1661`
        return out

    def account(self, account: str) -> Dict:
        """`B959` (`P20-07`): whether the home exists, without making it.
        Deliberately not `ensure`: nothing is made, started or woken."""
        exists = self.system.has_home(account)
        # `B1684`: and the folder its commands are given as
        # `$PANTHEON_PROJECTS`, so the gate reads a path spelled against it
        # where the command will find it — this daemon's value, not a guess.
        return {"account": account, "exists": exists,
                "home": str(self.system.home(account)) if exists else None,
                "projects_env": str(self.system.projects_env(account))}

    def settings(self) -> Dict:
        root = self.system.projects_root()
        return {"sudo": self.system.sudo, "network": self.system.network,
                "screen": [P.SCREEN_WIDTH, P.SCREEN_HEIGHT],
                "admins": sorted(self.system.admin_accounts),  # `B1424`
                "shared_projects": {s: sorted(a) for s, a in  # `B2564`
                                    sorted(self.system.shared_projects.items())},
                # `B1642`: where each person's projects folder is here, and
                # whether anything is mounted there.
                "projects_root": str(root), "projects_mounted": root.is_dir(),
                **self.system.network_report(),  # `P20-06`
                **self.system.closed_report(),  # `B2791`
                **self.system.memory_report(),
                **self.system.cpus_report(),
                **self.system.placement_report(),
                **self.system.own_images_report()}

    def config(self, body: Dict) -> Dict:
        if "sudo" in body:
            if not isinstance(body["sudo"], bool):
                raise WorkstationError("bad_request", "“sudo” is true or false.")
            self.system.set_sudo(body["sudo"])
        # `P20-06`: the admin's network mode, held here as far as this machine
        # can hold it (`System.network_report` says how far that is).
        if "network" in body:
            if body["network"] not in P.NETWORK_MODES:
                raise WorkstationError("bad_request",
                                       f"“network” is one of {', '.join(P.NETWORK_MODES)}.")
            self.system.set_network(body["network"])
        # `B2791`: the ranges an admin marked out-of-band, refused in every mode.
        if "closed" in body:
            from workstation import netrules
            try:
                self.system.set_closed(netrules.clean_closed(body["closed"]))
            except ValueError as e:
                raise WorkstationError("bad_request", f"“closed” is a list of network ranges: {e}.")
        # The VM backend's memory for each machine, in MiB; null is automatic.
        if "memory_mib" in body:
            size = body["memory_mib"]
            if not self.system.memory_report():
                raise WorkstationError("bad_request", MEMORY_NOT_HERE)
            if size is not None and (isinstance(size, bool) or not isinstance(size, int)
                                     or not P.VM_MEMORY_MIN_MIB <= size <= P.VM_MEMORY_MAX_MIB):
                raise WorkstationError(
                    "bad_request", f"“memory_mib” is a whole number of MiB from "
                    f"{P.VM_MEMORY_MIN_MIB} to {P.VM_MEMORY_MAX_MIB}, or null for automatic.")
            self.system.set_memory(size)
        # The VM backend's pool of processors for each machine; null is every
        # processor its host has. Above the host's, it is held at the host's.
        if "cpus_max" in body:
            pool = body["cpus_max"]
            if not self.system.cpus_report():
                raise WorkstationError("bad_request", CPUS_NOT_HERE)
            if pool is not None and (isinstance(pool, bool) or not isinstance(pool, int)
                                     or not P.VM_CPUS_MIN <= pool <= P.VM_CPUS_MAX):
                raise WorkstationError(
                    "bad_request", f"“cpus_max” is a whole number of processors from "
                    f"{P.VM_CPUS_MIN} to {P.VM_CPUS_MAX}, or null for all of the host's.")
            self.system.set_cpus_max(pool)
        # `B1424`: who may reach every person's projects folder.
        if "admins" in body:
            admins = body["admins"]
            if (not isinstance(admins, list) or len(admins) > 10_000
                    or not all(isinstance(a, str) and P.ACCOUNT_RE.match(a) for a in admins)):
                raise WorkstationError("bad_request", "“admins” is a list of workstation accounts.")
            self.system.set_admins(admins)
        # `B2564`: every shared Code project and who edits it.
        if "shared_projects" in body:
            before = self.system.shared_projects
            self.system.set_shared_projects(check_shared_projects(body["shared_projects"]))
            self._end_shared(before)
        # Placement: where each person's VM machine is (`protocol.PLACEMENTS`).
        if "placement" in body:
            if not self.system.placement_report():
                raise WorkstationError("bad_request", PLACEMENT_NOT_HERE)
            default, people = check_placement(body["placement"])
            self.system.set_placement(default, people)
        # Own images: who runs which of the admin's images (`ROUTES["config"]`).
        # After placement, so a body that moves a person and gives them an
        # image is read in that order.
        if "own_images" in body:
            if not self.system.own_images_report():
                raise WorkstationError("bad_request", OWN_IMAGES_NOT_HERE)
            from workstation.own_images import check_people   # it imports this module
            self.system.set_own_images(check_people(body["own_images"]))
        return self.settings()

    def clock(self, body: Dict) -> Dict:
        """`B984`: this machine's clock, stepped first when `step_s` asks."""
        if "step_s" in body:
            step = body["step_s"]
            if (isinstance(step, bool) or not isinstance(step, (int, float))
                    or not math.isfinite(step) or abs(step) > P.MAX_CLOCK_STEP_S):
                raise WorkstationError("bad_request", "“step_s” is a number of seconds.")
            self.system.step_clock(float(step))
        return {"time": self.system.clock_now()}

    def holder(self, account: str) -> Dict:
        with self._lock:
            return dict(self._holders.get(account) or {"holder": "agent", "since": None})

    def ensure(self, account: str) -> Dict:
        made = self.system.ensure(account)
        projects = self.system.make_project_dirs(account)  # `B1424`
        if any(account in a for a in self.system.shared_projects.values()):
            self.system.make_shared_dirs()   # `B2564`: their groups, now they are here
        display = self.system.wake(account) or made.get("display")
        return {"account": account, "home": made["home"], "display": display,
                "created": bool(made.get("created")), "sudo": self.system.sudo,
                "screen": [P.SCREEN_WIDTH, P.SCREEN_HEIGHT],
                "holder": self.holder(account)["holder"],
                "projects": str(projects[0]) if projects else None}

    def _end_shared(self, before: Dict[str, Tuple[str, ...]]) -> None:
        """Whoever a shared project was taken from has no terminal in it any
        more, nor anything else started there."""
        root = self.system.shared_root()
        for slug, accounts in before.items() if root is not None else ():
            for account in set(accounts) - set(self.system.shared_projects.get(slug, ())):
                self.procs.close_under(account, Path(os.path.realpath(root / slug)))

    def reset(self, account: str) -> Dict:
        self.browsers.stop(account)   # `P25-05`: its profile goes with the home
        self.phones.stop(account)     # `B1751`: and its phone's devices with it
        names = self._names.pop(account, None)
        if names is not None:
            names.stop()              # `P27-04`: its files go with the home too
        self.procs.close_account(account)    # `code-ide` P1: its terminals, and
        self.watches.close_account(account)  # what its editor watched
        with self._lock:
            self._holders.pop(account, None)
            self._frames.pop(account, None)  # `B974`
        self._set_driver(account, False)   # `D-2026-10-31-01`: the fresh desktop is the agent's
        self.system.reset(account)
        return {"account": account, "reset": True}

    def restart(self, account: str) -> Dict:
        """`ROUTES["restart"]`: the account's desktop started again, nothing
        erased — its display and desktop session, not its browser's or its
        phone's screen, and nobody else's. Who holds the screen is kept."""
        self.system.ensure(account)
        self.system.screen(account).restart()
        with self._lock:
            self._frames.pop(account, None)  # `B974`: the next picture is a new one
        return {"account": account, "restarted": "desktop"}

    # -- power (`ROUTES["power"]`) -------------------------------------------------

    def power(self, account: str, body: Dict) -> Dict:
        """The account's power switch. Accounts here share one system, so there
        is no machine of theirs to turn off: `restart` is their desktop, `on`
        makes sure it is up, and `off` is refused with why."""
        action, by = self._power_ask(body)
        if action == "off":
            raise WorkstationError("bad_request", NO_POWER_SWITCH)
        if action == "restart":
            self._power_clear(account, by)
            self.restart(account)
        elif action == "on":
            self.ensure(account)
        return {**self.power_status(account), "acted": None if action == "status" else action}

    @staticmethod
    def _power_ask(body: Dict) -> Tuple[str, str]:
        action, by = body.get("action"), body.get("by", "agent")
        if action not in P.POWER_ACTIONS:
            raise WorkstationError("bad_request", "The power switch is asked for "
                                   + ", ".join(P.POWER_ACTIONS) + ".")
        if by not in P.HOLDERS:
            raise WorkstationError("bad_request", "“by” is “agent” or “person”.")
        return action, by

    def power_status(self, account: str) -> Dict:
        """What is going on in it, looked at and never started: the commands
        running for a caller now, the windows open on its desktop, and its
        live terminals and editors' servers."""
        windows: List[str] = []
        try:
            windows = self.system.screen(account).windows()
        except (WorkstationError, AttributeError):
            pass  # a screen that is not up has no window open
        with self._lock:
            working = self._working.get(account, 0)
        procs = [p for p in self.procs.list(account)["procs"] if p.get("running")]
        return {"account": account, "state": "on", "scope": "desktop", "held": False,
                "working": working, "windows": windows[:P.MAX_POWER_WINDOWS],
                "procs": sum(1 for p in procs if p.get("kind") == "pty"),
                "holder": self.holder(account)["holder"]}

    def _power_clear(self, account: str, by: str) -> None:
        """Raises `busy` when an agent may not cut the power now: a person has
        the screen, or a command is still running in it after a wait."""
        if by == "person":
            return
        deadline = time.monotonic() + P.POWER_WAIT_S
        while True:
            now = self.power_status(account)
            if now["holder"] == "person":
                raise WorkstationError("busy", POWER_HELD_BY_PERSON)
            if not now["working"]:
                return
            if time.monotonic() >= deadline:
                raise WorkstationError("busy", POWER_STILL_WORKING)
            time.sleep(0.5)

    @contextlib.contextmanager
    def _in_flight(self, account: str):
        """A command running in this account's workstation, counted."""
        with self._lock:
            self._working[account] = self._working.get(account, 0) + 1
        try:
            yield
        finally:
            with self._lock:
                left = self._working.get(account, 1) - 1
                if left > 0:
                    self._working[account] = left
                else:
                    self._working.pop(account, None)

    def starting_point(self, account: str, body: Dict) -> Dict:
        """`B1733`. `ROUTES["starting_point"]`: ask, save or forget the
        account's starting point — what `reset` puts back."""
        action = body.get("action")
        if action not in P.STARTING_POINT_ACTIONS:
            raise WorkstationError("bad_request", "A starting point is asked to "
                                   + ", ".join(P.STARTING_POINT_ACTIONS) + ".")
        if action == "save":
            return self.system.save_starting_point(account)
        if action == "forget":
            return self.system.forget_starting_point(account)
        return self.system.starting_point(account)

    def cpus(self, account: str, body: Dict) -> Dict:
        """`ROUTES["cpus"]`: the processors of the account's own machine,
        asked or chosen (`System.machine_cpus` checks the count)."""
        if "cpus" in body:
            count = body["cpus"]
            if count is not None and (isinstance(count, bool) or not isinstance(count, int)
                                      or count < P.VM_CPUS_MIN):
                raise WorkstationError("bad_request", "“cpus” is a whole number of processors, "
                                       "or null for the default.")
        return self.system.machine_cpus(account, body)

    def stop_code(self) -> None:
        """`code-ide` P1. Every account's processes and watches, when the
        daemon stops: no terminal outlives its daemon."""
        self.procs.stop_all()
        self.watches.stop_all()

    def stop_names(self) -> None:
        """`P27-04`. Every account's names proxy, when the daemon stops."""
        with self._lock:
            items = list(self._names.values())
            self._names.clear()
        for n in items:
            n.stop()

    def names(self, account: str, body: Dict) -> Dict:
        """`P27-04`. The account's whole set of mapped names and pinned
        certificates (`ROUTES["names"]`), made so; a change to what the browser
        reads restarts it on its next action."""
        from workstation.names import AccountNames, NamesRefused
        self.ensure(account)
        with self._lock:
            n = self._names.get(account)
            if n is None:
                prefix, env = self.system.run_as(account)
                n = AccountNames(self.system.home(account), prefix, env,
                                 own=lambda paths, a=account: self.system.own(a, paths))
                self._names[account] = n
        try:
            out = n.apply(body)
        except NamesRefused as e:
            raise WorkstationError("bad_request", e.message) from None
        if out["changed"]:
            self.browsers.stop(account)
        return out

    def control(self, account: str, body: Dict) -> Dict:
        who = body.get("holder")
        if who not in P.HOLDERS:
            raise WorkstationError("bad_request", "“holder” is “agent” or “person”.")
        with self._lock:
            rec = {"holder": who, "since": time.time()}
            self._holders[account] = rec
        # `D-2026-10-31-01`: the person's viewer drives exactly while they hold it.
        self._set_driver(account, who == "person")
        return dict(rec)

    def _set_driver(self, account: str, person: bool) -> None:
        try:
            screen = self.system.screen(account)
        except WorkstationError:
            return  # no account yet: its display, when it starts, starts as the agent's
        screen.set_driver(person)
        # `D-2026-11-01-01`: and the browser's screen, which has the same
        # holder — one person at the wheel, on either screen.
        browser_screen = self.system.browser_display(account)
        if browser_screen is not None:
            browser_screen.set_driver(person)
        # `B1751`: and the phone's.
        phone_of = getattr(self.system, "phone_display", None)
        phone_screen = phone_of(account) if callable(phone_of) else None
        if phone_screen is not None:
            phone_screen.set_driver(person)

    # -- `D-2026-10-31-01`: the live desktop ----------------------------------

    def desktop(self, account: str) -> Dict:
        """What `ROUTES["desktop"]` answers without an upgrade: whether this
        account's display streams, and who holds it. Starts the display, as a
        screenshot would, so the answer is about a display that is running."""
        self.system.ensure(account)
        self.system.wake(account)
        screen = self.system.screen(account)
        kind = screen.desktop_kind
        out: Dict = {"kind": kind if kind in P.DESKTOP_KINDS else None,
                     "holder": self.holder(account)["holder"]}
        if out["kind"] is None:
            out["why"] = screen.desktop_why
        return out

    @contextlib.contextmanager
    def desktop_upstream(self, account: str, viewer: str):
        """`(socket, path, authorization)`: a connection to where this
        account's stream is served and how to ask for it there — the
        display's own websocket here, with that viewer's login. The VM
        backend's host answers with the person's machine instead
        (`workstation/vm.py`), and `Handler._desktop` is the same for both."""
        if viewer not in P.DESKTOP_VIEWERS:
            raise WorkstationError("bad_request",
                                   f"“viewer” is one of {', '.join(P.DESKTOP_VIEWERS)}.")
        self.system.ensure(account)
        port, authorization = self.system.screen(account).desktop(viewer)
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=10.0)
        except OSError as e:
            raise WorkstationError("unavailable", f"The live desktop did not answer ({e}).")
        try:
            yield sock, "/websockify", authorization
        finally:
            _close(sock)

    # -- `D-2026-11-01-01`: the browser's own screen ---------------------------

    def browser_screen(self, account: str) -> Dict:
        """What `ROUTES["browser_screen"]` answers without an upgrade: whether
        the account's browser has a screen of its own that streams, and who
        holds it. Starts the browser, as a `frame` would, so the answer is
        about a browser that is running — and a person who opens the window
        sees Firefox, not an empty screen."""
        from workstation.browser import BrowserError
        self.system.ensure(account)
        why = ""
        try:
            self.browsers.get(account).ensure_running()
        except BrowserError as e:
            why = e.message
        screen = self.system.browser_display(account)
        kind = screen.desktop_kind if screen is not None and not why else None
        out: Dict = {"kind": kind if kind in P.DESKTOP_KINDS else None,
                     "holder": self.holder(account)["holder"]}
        if out["kind"] is None:
            out["why"] = why or (screen.desktop_why if screen is not None else
                                 "This workstation's browser has no screen of its own; it is "
                                 "shown as pictures.")
        return out

    @contextlib.contextmanager
    def browser_screen_upstream(self, account: str, viewer: str):
        """`desktop_upstream`, for the browser's screen: its display's own
        websocket with that viewer's login. The browser is started first if it
        is not running (a stream opened after a restart of the workstation
        shows Firefox coming up, not a screen with nothing on it); one that
        will not start is a line in the log, and the screen still streams."""
        from workstation.browser import BrowserError
        if viewer not in P.DESKTOP_VIEWERS:
            raise WorkstationError("bad_request",
                                   f"“viewer” is one of {', '.join(P.DESKTOP_VIEWERS)}.")
        self.system.ensure(account)
        screen = self.system.browser_display(account)
        if screen is None:
            raise WorkstationError("unavailable", "This workstation's browser has no screen of "
                                                  "its own; it is shown as pictures.")
        try:
            self.browsers.get(account).ensure_running()
        except BrowserError as e:
            logger.warning("browser screen for %s: the browser did not start: %s", account,
                           e.message)
        port, authorization = screen.desktop(viewer)
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=10.0)
        except OSError as e:
            raise WorkstationError("unavailable", f"The browser's screen did not answer ({e}).")
        try:
            yield sock, "/websockify", authorization
        finally:
            _close(sock)

    # -- `B1751`: the phone --------------------------------------------------------

    def phone(self, account: str, body: Dict) -> Dict:
        """One action on the account's phone (`ROUTES["phone"]`)."""
        from workstation.phone import PhoneError
        action = body.get("action")
        if action not in P.PHONE_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“action” is one of {', '.join(P.PHONE_ACTIONS)}.")
        who = body.get("holder") or "agent"
        if who not in P.HOLDERS:
            raise WorkstationError("bad_request", "“holder” is “agent” or “person”.")
        if (who == "agent" and action not in P.PHONE_LOOK_ACTIONS
                and self.holder(account)["holder"] == "person"):
            raise WorkstationError(
                "busy", "A person has taken over this workstation's screens, the phone's "
                        "among them. Wait for them to hand it back, or ask them what they need.")
        self.system.ensure(account)
        phone = self.phones.get(account)
        try:
            if action == "status":
                return phone.info()
            if action == "start":
                return phone.start(body.get("device"))
            if action == "preview":
                return phone.preview(body.get("device"))
            if action == "edition":
                return phone.select_edition(body.get("edition"))
            if action == "usb":
                if not getattr(phone, "native_android_usb", False):
                    raise WorkstationError("unavailable", "USB shared folders need the dedicated Android host.")
                from workstation.phone_usb import operation
                return operation(phone, body.get("operation"), body.get("connection"), body.get("name"),
                                 body.get("data_b64"), body.get("expected"))
            if action == "transfer":
                return phone.transfer(body.get("name"), body.get("data_b64"))
            if action == "app":
                # `B2330`: an app the Code window built, installed and opened.
                return phone.app(body.get("name"), body.get("data_b64"), body.get("package"),
                                 body.get("launch") is not False)
            if action == "install":
                # `B1756`: a device picked and not here yet is installed, then
                # booted. The SDK License is a person's to accept, never the agent's.
                accept = body.get("accept_license") is True
                if accept and who != "person":
                    raise WorkstationError("bad_request", "Only a person accepts the Android SDK "
                                                          "License, in the Phone room.")
                return phone.install(body.get("device"), accept=accept)
            if action == "stop":
                return phone.stop()
            if action == "device":
                device = body.get("device")
                if not isinstance(device, str) or device not in P.PHONE_DEVICES:
                    raise WorkstationError("bad_request",
                                           f"“device” is one of {', '.join(P.PHONE_DEVICES)}.")
                if phone.running():
                    change = phone.preview if phone.mode() == "mobile_view" else phone.start
                    return dict(change(device), action="device")
                with phone.lock:
                    phone.device = device
                    phone._save_device()
                return phone.info("device")
            if action == "button":
                return phone.button(body.get("button"))
            if action == "posture":
                return phone.set_posture(body.get("posture"))
            if action == "rotate":
                return phone.rotate()
            if action == "open_url":
                return phone.open_url(body.get("url"))
            if action == "marks":
                got = phone.marks()
                w, h = phone.screen_size()
                marks = [m for m in (_clean_mark(raw, (w, h))
                                     for raw in (got.get("marks") or [])[:P.MAX_MARKS])
                         if m is not None]
                out: Dict = {"source": "a11y", "marks": marks, "windows": got.get("windows") or [],
                             "width": w, "height": h}
                if got.get("why"):
                    out["why"] = str(got["why"])[:300]
                return out
            if action == "screenshot":
                phone.ensure_shown()
                if not phone.stream_ready():
                    phone._on()  # says why there is no capture, including early boot
                    raise WorkstationError("unavailable", "The phone's display is not ready yet. Try again shortly.")
                phone.touch()
                return dict(self._phone_shot(phone.screen, str(body.get("format") or "png")),
                            mode=phone.mode(), state=phone.state)
            phone._on()
            screen = phone.screen
            # input: the input action is "input" here, "action" being the phone's
            act = _validated_action({**body, "action": body.get("input")},
                                    size=(screen.width, screen.height))
            if act["action"] == "wait":
                time.sleep(act["ms"] / 1000)
            else:
                screen.send(act)
            out = {"ok": True, "action": act["action"]}
            if body.get("screenshot_after"):
                time.sleep(0.5)
                out["screenshot"] = dict(self._phone_shot(screen, "png"), mode=phone.mode())
            return out
        except PhoneError as e:
            raise WorkstationError(e.code if e.code in P.ERRORS else "unavailable", e.message)

    @staticmethod
    def _phone_shot(screen, fmt: str) -> Dict:
        if fmt not in P.SCREENSHOT_FORMATS:
            raise WorkstationError("bad_request", f"format is one of {', '.join(P.SCREENSHOT_FORMATS)}.")
        data, mime = screen.grab(fmt)
        return {"mime": mime, "data_b64": base64.b64encode(data).decode(),
                "width": screen.width, "height": screen.height,
                "digest": hashlib.sha256(data).hexdigest()[:16]}

    def phone_screen(self, account: str) -> Dict:
        """What `ROUTES["phone_screen"]` answers without an upgrade: whether
        the phone's screen streams now, and who holds it. Starts nothing."""
        self.system.ensure(account)
        phone = self.phones.get(account)
        phone.ensure_shown()
        screen = phone.screen
        kind = screen.desktop_kind if screen is not None and phone.stream_ready() else None
        out: Dict = {"kind": kind if kind in P.DESKTOP_KINDS else None,
                     "holder": self.holder(account)["holder"]}
        if out["kind"] is None:
            info = phone.info()
            out["why"] = info.get("why") or {
                "starting": "The phone is booting.",
                "off": "The phone is off."}.get(info["state"], "The phone has no live screen.")
        return out

    @contextlib.contextmanager
    def phone_screen_upstream(self, account: str, viewer: str):
        """`desktop_upstream`, for the phone's screen. While a viewer is
        connected the phone is watched, and is not stopped for being idle."""
        if viewer not in P.DESKTOP_VIEWERS:
            raise WorkstationError("bad_request",
                                   f"“viewer” is one of {', '.join(P.DESKTOP_VIEWERS)}.")
        self.system.ensure(account)
        phone = self.phones.get(account)
        phone.ensure_shown()
        if phone.screen is None or not phone.stream_ready():
            raise WorkstationError("unavailable", "The phone is not on, so its screen has "
                                                  "nothing to show.")
        port, authorization = phone.screen.desktop(viewer)
        try:
            sock = socket.create_connection(("127.0.0.1", port), timeout=10.0)
        except OSError as e:
            raise WorkstationError("unavailable", f"The phone's screen did not answer ({e}).")
        with phone.lock:
            phone.watchers += 1
        try:
            yield sock, "/websockify", authorization
        finally:
            with phone.lock:
                phone.watchers -= 1
                phone.touch()
            _close(sock)

    # -- paths ------------------------------------------------------------------

    def resolve(self, account: str, raw: Optional[str], *, default_home: bool = True) -> Path:
        """A request path, resolved, and refused if it leaves the home — unless
        `sudo` is on, when the agent is root-equivalent and a jail is fiction."""
        home = self.system.home(account)
        if raw is None or str(raw).strip() == "":
            if default_home:
                return home
            raise WorkstationError("bad_request", "A path is needed.")
        raw = str(raw)
        if "\x00" in raw:
            raise WorkstationError("bad_request", "A path cannot contain a NUL byte.")
        if raw == "~" or raw.startswith("~/"):
            candidate = home / raw[2:]
        else:
            p = Path(raw)
            candidate = p if p.is_absolute() else home / p
        real = Path(os.path.realpath(candidate))
        if not self.system.sudo:
            home_real = Path(os.path.realpath(home))
            # `B1417`. The shared projects folder is a second place to work.
            # Resolved with `realpath` like the request itself, so a symlink
            # planted INSIDE it that points out of it lands outside it and is
            # refused here exactly as one in the home is (`test_a_symlink_out_
            # of_the_home_is_refused` is the same rule).
            #
            # `B1424`. Not the shared root itself: the account's own folder in
            # it, or — for an account the admin list names — all of it.
            if account in self.system.admin_accounts:
                projects = [Path(os.path.realpath(root)) for root in self.system.shared_roots
                            if Path(root).is_dir()]
            else:
                # `B2564`: and each shared project they edit.
                projects = self.system.project_dirs(account) + self.system.shared_dirs(account)
            allowed = [home_real] + projects
            if not any(real == root or root in real.parents for root in allowed):
                shared = [str(r) for r in projects]
                where = (f"your workstation home ({home})"
                         + (f" or your projects folder ({', '.join(shared)})"
                            if shared else ""))
                raise WorkstationError(
                    "outside_home",
                    f"{raw} is outside {where}. Work inside it, or ask an "
                    "admin to turn sudo on for the workstation.")
        return real

    # -- exec -------------------------------------------------------------------

    def _exec_prepare(self, account: str, body: Dict):
        command = body.get("command")
        if not isinstance(command, str) or not command.strip():
            raise WorkstationError("bad_request", "“command” is the text to run.")
        shell = body.get("shell") or "bash"
        if shell not in P.SHELLS:
            raise WorkstationError("bad_request", f"“shell” is one of {', '.join(P.SHELLS)}.")
        try:
            timeout = float(body.get("timeout_s") or P.DEFAULT_EXEC_TIMEOUT_S)
        except (TypeError, ValueError):
            raise WorkstationError("bad_request", "“timeout_s” is a number of seconds.")
        timeout = max(1.0, min(timeout, P.MAX_EXEC_TIMEOUT_S))
        env_in = body.get("env") or {}
        if not isinstance(env_in, dict) or not all(
                isinstance(k, str) and _ENV_KEY_RE.match(k) and isinstance(v, str)
                for k, v in env_in.items()):
            raise WorkstationError("bad_request", "“env” maps variable names to text.")
        stdin = body.get("stdin")
        if stdin is not None and not isinstance(stdin, str):
            raise WorkstationError("bad_request", "“stdin” is text.")
        self._ready(account)
        prefix, env = self.system.run_as(account)
        # `B1643`: never unset. With nothing mounted the variable names the
        # folder that is not there, so a `cd "$PANTHEON_PROJECTS"/'<folder>'`
        # fails naming it instead of going to `/<folder>` (a hire's `tmp` is
        # `/tmp`); Pantheon says why (`workstation_tools.no_projects_sentence`).
        # `B1684`: by the one rule `account` reports it by.
        env[P.PROJECTS_ENV] = str(self.system.projects_env(account))
        env = self._shared_git({**env, **env_in}, account)
        with self.system.acting_as(account):
            cwd = self.resolve(account, body.get("cwd"))
            if not cwd.is_dir():
                raise WorkstationError("not_found",
                                       f"{body.get('cwd')} is not a directory in the workstation.")
            # The script goes through a file, not `-c`: one argument is capped
            # at 128 KiB by the kernel, and a heredoc that writes a file is longer.
            scratch = self.system.home(account) / ".cache" / "pantheon-run"
            scratch.mkdir(parents=True, exist_ok=True)
            self.system.own(account, [scratch.parent, scratch])
            suffix = ".py" if shell == "python" else ".sh"
            script = scratch / f"{secrets.token_hex(8)}{suffix}"
            script.write_text(command, encoding="utf-8")
            self.system.own(account, [script])
        interpreter = ["python3", "-u"] if shell == "python" else ["bash"]
        argv = [*prefix, *interpreter, str(script)]
        return argv, env, cwd, timeout, stdin, script

    def exec(self, account: str, body: Dict,
             on_chunk: Optional[Callable[[str, str], None]] = None,
             prepared: Optional[Tuple] = None,
             caller_gone: Optional[Callable[[], bool]] = None) -> Dict:
        prepared = prepared or self._exec_prepare(account, body)
        with self._in_flight(account):   # `ROUTES["power"]` waits for it
            return self._exec(account, prepared, on_chunk, caller_gone)

    def _exec(self, account: str, prepared: Tuple,
              on_chunk: Optional[Callable[[str, str], None]],
              caller_gone: Optional[Callable[[], bool]]) -> Dict:
        argv, env, cwd, timeout, stdin, script = prepared
        started = time.monotonic()
        out, err = _Tail(P.MAX_OUTPUT_BYTES), _Tail(P.MAX_OUTPUT_BYTES)
        timed_out = False
        try:
            proc = subprocess.Popen(
                argv, cwd=str(cwd), env=env, start_new_session=True,
                stdin=subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        except OSError as e:
            self._discard(account, script)
            raise WorkstationError("unavailable", f"The command could not be started: {e}.")

        # `B965` (found by `P20-03`): a caller that went away (a stopped turn) left
        # its command running — a chatty one blocked on a full pipe until its
        # own timeout, an hour for `bash`. Now a failed write, or the caller's
        # socket closing while the command is quiet, kills the process group.
        gone = threading.Event()

        def pump(stream, tail: _Tail, label: str) -> None:
            for chunk in iter(lambda: stream.read1(65536), b""):
                tail.add(chunk)
                if on_chunk is not None and not gone.is_set():
                    try:
                        on_chunk(label, chunk.decode("utf-8", errors="replace"))
                    except OSError:
                        gone.set()
                        _kill_group(proc)

        readers = [threading.Thread(target=pump, args=(proc.stdout, out, "stdout"), daemon=True),
                   threading.Thread(target=pump, args=(proc.stderr, err, "stderr"), daemon=True)]
        for t in readers:
            t.start()
        if stdin is not None:
            try:
                proc.stdin.write(stdin.encode("utf-8"))
                proc.stdin.close()
            except OSError:
                # The command exited without reading its input (a broken
                # pipe). Its exit code and output are the answer, not this.
                pass
        deadline = started + timeout
        while True:
            try:
                proc.wait(timeout=max(0.0, min(0.5, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                if time.monotonic() >= deadline:
                    timed_out = True
                    _kill_group(proc)
                    break
                if gone.is_set() or (caller_gone is not None and caller_gone()):
                    gone.set()
                    _kill_group(proc)
                    break
        for t in readers:
            t.join(timeout=5)
        self._discard(account, script)
        code = proc.returncode if proc.returncode is not None else -9
        return {"stdout": out.text(), "stderr": err.text(),
                "exit_code": 124 if timed_out else code, "timed_out": timed_out,
                "truncated": out.truncated or err.truncated,
                "duration_ms": int((time.monotonic() - started) * 1000), "cwd": str(cwd)}

    def _discard(self, account: str, script: Path) -> None:
        with self.system.acting_as(account):
            script.unlink(missing_ok=True)

    # -- files ------------------------------------------------------------------

    def _ready(self, account: str) -> None:
        """The account, made, with its projects folder made (`B1424`) — before
        every command and every file call. `B1642`: a hire's file tools work in
        that folder, and its first call may be an `ls` or a `write_file`, which
        the jail refused while only `ensure` and `exec` made it."""
        self.system.ensure(account)
        self.system.make_project_dirs(account)

    def read(self, account: str, body: Dict) -> Dict:
        self._ready(account)
        offset = _int(body.get("offset"), 0, "offset")
        max_bytes = min(_int(body.get("max_bytes"), P.MAX_FILE_BYTES, "max_bytes"), P.MAX_FILE_BYTES)
        with self.system.acting_as(account):
            path = self.resolve(account, body.get("path"), default_home=False)
            if not path.is_file():
                raise WorkstationError("not_found", f"There is no file at {body.get('path')}.")
            size = path.stat().st_size
            with open(path, "rb") as f:
                f.seek(max(0, offset))
                data = f.read(max(0, max_bytes))
        return {"path": str(path), "size": size, "data_b64": base64.b64encode(data).decode(),
                "truncated": max(0, offset) + len(data) < size}

    def write(self, account: str, body: Dict) -> Dict:
        self._ready(account)
        try:
            data = base64.b64decode(str(body.get("data_b64") or ""), validate=True)
        except (ValueError, TypeError):
            raise WorkstationError("bad_request", "“data_b64” is not base64.")
        if len(data) > P.MAX_FILE_BYTES:
            raise WorkstationError("too_large", f"A file is at most {P.MAX_FILE_BYTES:,} bytes.")
        with self.system.acting_as(account):
            return self._write(account, body, data)

    def _write(self, account: str, body: Dict, data: bytes) -> Dict:
        path = self.resolve(account, body.get("path"), default_home=False)
        if path.is_dir():
            raise WorkstationError("bad_request", f"{body.get('path')} is a directory.")
        made: List[Path] = []
        if body.get("make_dirs", True):
            parent = path.parent
            missing = []
            while not parent.exists():
                missing.append(parent)
                parent = parent.parent
            path.parent.mkdir(parents=True, exist_ok=True)
            made.extend(reversed(missing))
        elif not path.parent.is_dir():
            raise WorkstationError("not_found", f"The folder for {body.get('path')} does not exist.")
        with open(path, "ab" if body.get("append") else "wb") as f:
            f.write(data)
        self.system.own(account, [*made, path])
        st = path.stat()
        out = {"path": str(path), "size": st.st_size}
        # `B2528`. A folder that cannot keep the account's ownership — a
        # Windows or macOS drive shared into Docker, or a VM's 9p share whose
        # host refuses `chown` (`security_model=none` ignores it) — leaves the
        # file root's. The account can still read, write and run it through
        # the folder's group, but `chmod` on it is refused, which is what
        # stopped the owner's agent ("chmod not permitted", 2026-12-12). Said,
        # so the agent is told why instead of retrying.
        want = self.system.owner_uid(account)
        if want is not None and st.st_uid != want:
            out["owner_kept"] = False
        return out

    def list(self, account: str, body: Dict) -> Dict:
        self._ready(account)
        with self.system.acting_as(account):
            return self._list(account, body)

    def _list(self, account: str, body: Dict) -> Dict:
        root = self.resolve(account, body.get("path"))
        if not root.is_dir():
            raise WorkstationError("not_found", f"{body.get('path') or '~'} is not a directory.")
        limit = min(_int(body.get("max_entries"), P.MAX_LIST_ENTRIES, "max_entries"),
                    P.MAX_LIST_ENTRIES)
        entries: List[Dict] = []
        truncated = False
        walker = os.walk(root) if body.get("recursive") else [(str(root), None, None)]
        for dirpath, _dirs, _files in walker:
            names = sorted(os.listdir(dirpath)) if _dirs is None else sorted(_dirs + _files)
            for name in names:
                if len(entries) >= limit:
                    truncated = True
                    break
                full = Path(dirpath) / name
                try:
                    st = full.lstat()
                except OSError:
                    continue
                kind = ("symlink" if os.path.islink(full) else "dir" if full.is_dir()
                        else "file" if full.is_file() else "other")
                entries.append({"path": str(full.relative_to(root)), "type": kind,
                                "size": st.st_size, "mtime": st.st_mtime})
            if truncated:
                break
        return {"path": str(root), "entries": entries, "truncated": truncated}

    def _shared_git(self, env: Dict[str, str], account: str) -> Dict[str, str]:
        """`B2564`. A shared project's folder belongs to no one of its editors,
        so git would call each repository in it of dubious ownership. Each
        shared project the account edits is named `safe.directory`, after any
        entries the caller set, through git's environment configuration."""
        dirs = self.system.shared_dirs(account)
        if not dirs:
            return env
        env = dict(env)
        try:
            n = int(env.get("GIT_CONFIG_COUNT") or 0)
        except ValueError:
            n = 0
        for folder in dirs:
            for value in (str(folder), f"{folder}/*"):
                env[f"GIT_CONFIG_KEY_{n}"] = "safe.directory"
                env[f"GIT_CONFIG_VALUE_{n}"] = value
                n += 1
        env["GIT_CONFIG_COUNT"] = str(n)
        return env

    # -- the Code surface (`code-ide` P1) ----------------------------------------

    def _proc_prepare(self, account: str, raw_cwd: Optional[str]):
        """`exec`'s way of running as the account (`_exec_prepare`), for a
        process that lives on: `(argv prefix, environment, cwd)`."""
        self._ready(account)
        prefix, env = self.system.run_as(account)
        env[P.PROJECTS_ENV] = str(self.system.projects_env(account))
        env = self._shared_git(env, account)
        with self.system.acting_as(account):
            cwd = self.resolve(account, raw_cwd)
            if not cwd.is_dir():
                raise WorkstationError("not_found", f"{raw_cwd} is not a directory in the "
                                                    "workstation.")
        return prefix, env, cwd

    def _code(self, call: Callable[[], Dict]) -> Dict:
        from workstation.code_procs import ProcError
        from workstation.code_search import SearchError
        try:
            return call()
        except (ProcError, SearchError) as e:
            raise WorkstationError(e.code, e.message)

    def proc_open(self, account: str, body: Dict) -> Dict:
        return self._code(lambda: self.procs.open(account, body))

    def proc_read(self, account: str, body: Dict) -> Dict:
        return self._code(lambda: self.procs.read(account, body))

    def proc_write(self, account: str, body: Dict) -> Dict:
        return self._code(lambda: self.procs.write(account, body))

    def proc_resize(self, account: str, body: Dict) -> Dict:
        return self._code(lambda: self.procs.resize(account, body))

    def proc_close(self, account: str, body: Dict) -> Dict:
        return self._code(lambda: self.procs.close(account, body))

    def proc_list(self, account: str, body: Dict) -> Dict:
        return self._code(lambda: self.procs.list(account))

    def search(self, account: str, body: Dict) -> Dict:
        """`ROUTES["search"]`: as the account, in a folder its jail allows."""
        from workstation.code_search import search
        self._ready(account)
        prefix, env = self.system.run_as(account)
        with self.system.acting_as(account):
            root = self.resolve(account, body.get("path"))
            if not root.is_dir():
                raise WorkstationError("not_found", f"{body.get('path')} is not a folder in the "
                                                    "workstation.")
            # The plain walk reads files in this process, so it runs while
            # the daemon acts as the account.
            out = self._code(lambda: search(body, prefix, env, root))
        return {"path": str(root), **out}

    def watch(self, account: str, body: Dict) -> Dict:
        """`ROUTES["watch"]`: a folder the jail allows, watched as asked."""
        self._ready(account)
        with self.system.acting_as(account):
            root = self.resolve(account, body.get("path"))
            if not root.is_dir():
                raise WorkstationError("not_found", f"{body.get('path')} is not a folder in the "
                                                    "workstation.")
            try:
                # Made while acting as the account, so the folders it walks
                # are the ones the account can read.
                return self.watches.watch(account, root, body.get("since"), body.get("wait_ms"))
            except ValueError as e:
                raise WorkstationError("bad_request", str(e))

    # -- the screen -------------------------------------------------------------

    def screenshot(self, account: str, fmt: str = "png") -> Dict:
        if fmt not in P.SCREENSHOT_FORMATS:
            raise WorkstationError("bad_request", f"format is one of {', '.join(P.SCREENSHOT_FORMATS)}.")
        self.system.ensure(account)
        screen = self.system.screen(account)
        mark = screen.mark()  # `B974`
        data, mime = screen.grab(fmt)
        mark = screen.settle(mark)
        digest = hashlib.sha256(data).hexdigest()[:16]
        with self._lock:
            self._frames[account] = {"mark": mark, "at": time.monotonic(), "fmt": fmt,
                                     "digest": digest}
        return {"mime": mime, "data_b64": base64.b64encode(data).decode(),
                "width": screen.width, "height": screen.height,
                "digest": digest}

    def screenshot_unless(self, account: str, fmt: str, if_none_match: str = "") -> Optional[Dict]:
        """`B974`. The screenshot, or None — a `304` — when it is the frame
        `if_none_match` names. Until `B974` that was found by grabbing; now
        a screen that can tell (`Screen.unchanged`) is asked first, and the
        grab happens only when it says the screen moved, cannot tell, or the
        frame is older than `FRAME_TRUST_S`."""
        if if_none_match and self._still(account, fmt, if_none_match):
            return None
        shot = self.screenshot(account, fmt)
        return None if if_none_match and shot["digest"] == if_none_match else shot

    def _still(self, account: str, fmt: str, digest: str) -> bool:
        with self._lock:
            frame = self._frames.get(account)
            if (frame is None or frame["mark"] is None or frame["fmt"] != fmt
                    or frame["digest"] != digest or time.monotonic() - frame["at"] > FRAME_TRUST_S):
                return False
            mark = frame["mark"]
        return bool(self.system.screen(account).unchanged(mark))

    def marks(self, account: str) -> Dict:
        """`G2` (`D-2026-11-01-04`). `ROUTES["marks"]`: what on the account's
        screen can be clicked or typed into, as the desktop's accessibility
        tree describes it — each with its role, its name and its box in the
        screenshot's pixels — and its windows, so the caller knows which the
        tree describes and which it must read from the picture. Only boxes
        on the screen and only the fields the protocol names pass."""
        self.system.ensure(account)
        got = self.system.screen(account).marks()
        why = got.get("why")
        marks = [m for m in (_clean_mark(raw) for raw in (got.get("marks") or [])[:P.MAX_MARKS])
                 if m is not None]
        windows = [w for w in (_clean_window(raw) for raw in (got.get("windows") or [])[:64])
                   if w is not None]
        out: Dict = {"source": "a11y", "marks": marks, "windows": windows,
                     "width": P.SCREEN_WIDTH, "height": P.SCREEN_HEIGHT}
        if isinstance(why, str) and why.strip():
            out["why"] = why.strip()[:300]
        return out

    def _input_size(self, account: str) -> Optional[Tuple[int, int]]:
        """The screen `input`'s pixels are checked against: the protocol's,
        unless a backend's screen is another size (own images, `vm.py`)."""
        return None

    def input(self, account: str, body: Dict) -> Dict:
        action = _validated_action(body, self._input_size(account))
        who = body.get("holder") or "agent"
        if who not in P.HOLDERS:
            raise WorkstationError("bad_request", "“holder” is “agent” or “person”.")
        if who == "agent" and self.holder(account)["holder"] == "person":
            raise WorkstationError(
                "busy", "A person has taken over this workstation's screen. Wait for them to hand "
                        "it back, or ask them what they need.")
        self.system.ensure(account)
        if action["action"] == "wait":
            time.sleep(action["ms"] / 1000)
        else:
            self.system.screen(account).send(action)
        out: Dict = {"ok": True, "action": action["action"]}
        if body.get("screenshot_after"):
            time.sleep(0.3)
            out["screenshot"] = self.screenshot(account)
        return out


    def browser(self, account: str, body: Dict) -> Optional[Dict]:
        """`P25-05`. One action on the account's browser (`ROUTES["browser"]`);
        None for a `frame` the caller already has (a `304`)."""
        from workstation.browser import BrowserError
        action = body.get("action")
        if action not in P.BROWSER_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“action” is one of {', '.join(P.BROWSER_ACTIONS)}.")
        who = body.get("holder") or "agent"
        if who not in P.HOLDERS:
            raise WorkstationError("bad_request", "“holder” is “agent” or “person”.")
        if (who == "agent" and action not in P.WATCH_ACTIONS and action not in P.NOTE_ACTIONS
                and self.holder(account)["holder"] == "person"):
            raise WorkstationError(
                "busy", "A person has taken over this workstation's screen and its browser. Wait "
                        "for them to hand it back, or ask them what they need.")
        try:
            b = self.browsers.get(account)
            if action in P.NOTE_ACTIONS:
                return b.note(action, body, who=who)
            if action in P.WATCH_ACTIONS:
                since = body.get("since", 0)
                since = since if isinstance(since, int) and not isinstance(since, bool) and since >= 0 else 0
                if action == "activity":   # `D-2026-11-01-01`
                    return b.live(since)
                return b.frame(str(body.get("if_none_match") or ""), since)
            return b.act(action, body, who=who)
        except BrowserError as e:
            code = e.code if e.code in P.ERRORS else ("bad_request" if e.code in ("gone", "refused") else "unavailable")
            raise WorkstationError(code, e.message)

    # -- own images (`ROUTES["own_images"]`): the VM backend's host only -------

    def own_images(self) -> Dict:
        raise WorkstationError("not_found", "This workstation backend keeps no images of its own.")

    def own_image_add(self, reader, length: int, name: str, sha256: Optional[str]) -> Dict:
        raise WorkstationError("not_found", "This workstation backend keeps no images of its own.")

    def own_image_remove(self, image: str) -> Dict:
        raise WorkstationError("not_found", "This workstation backend keeps no images of its own.")

    def network(self, account: str, body: Dict) -> Dict:
        """`P16-20` / `D-2026-10-25-03`. As the account: name this machine's
        interfaces, or check whether one host answers on one port
        (`workstation/netcheck.py`). Runs inside the account's network mode —
        the kernel refuses an out-of-mode target, the same as it does the
        browser — and the caller has already decided, on the server, which
        hosts are in scope."""
        from workstation.netcheck import NetCheckError, act
        action = body.get("action")
        if action not in P.NETWORK_ACTIONS:
            raise WorkstationError("bad_request",
                                   f"“action” is one of {', '.join(P.NETWORK_ACTIONS)}.")
        self.system.ensure(account)
        try:
            return act(action, body)
        except NetCheckError as e:
            code = e.code if e.code in P.ERRORS else "bad_request"
            raise WorkstationError(code, e.message)


def _int(value, default: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int):
        raise WorkstationError("bad_request", f"“{name}” is a whole number.")
    return value


def _clean_box(raw, size: Optional[Tuple[int, int]] = None) -> Optional[List[int]]:
    """A box `[x, y, w, h]` of whole numbers on the screen (`size`, the
    protocol's by default), or None."""
    width, height = size or (P.SCREEN_WIDTH, P.SCREEN_HEIGHT)
    if not isinstance(raw, (list, tuple)) or len(raw) != 4:
        return None
    if not all(isinstance(v, int) and not isinstance(v, bool) for v in raw):
        return None
    x, y, w, h = raw
    if w < 1 or h < 1 or x < 0 or y < 0 or x + w > width or y + h > height:
        return None
    return [x, y, w, h]


def _text(raw, limit: int = P.MARK_NAME_MAX) -> str:
    return " ".join(str(raw or "").split())[:limit] if isinstance(raw, str) else ""


def _clean_mark(raw, size: Optional[Tuple[int, int]] = None) -> Optional[Dict]:
    """`G2`. One mark as the protocol says it, or None: what the reader
    printed is the account's process's words, so only these fields, shaped."""
    if not isinstance(raw, dict):
        return None
    box = _clean_box(raw.get("box"), size)
    if box is None:
        return None
    out = {"role": _text(raw.get("role"), 40), "name": _text(raw.get("name")), "box": box,
           "app": _text(raw.get("app"), 60)}
    if raw.get("editable") is True:
        out["editable"] = True
    if isinstance(raw.get("window"), int) and not isinstance(raw.get("window"), bool):
        out["window"] = raw["window"]
    return out


def _clean_window(raw) -> Optional[Dict]:
    if not isinstance(raw, dict):
        return None
    box = _clean_box(raw.get("box"))
    if box is None:
        return None
    marks = raw.get("marks")
    return {"app": _text(raw.get("app"), 60), "name": _text(raw.get("name")), "box": box,
            "role": _text(raw.get("role"), 40), "active": raw.get("active") is True,
            "id": raw.get("id") if isinstance(raw.get("id"), int) else -1,
            "marks": marks if isinstance(marks, int) and not isinstance(marks, bool) else 0}


def _validated_action(body: Dict, size: Optional[Tuple[int, int]] = None) -> Dict:
    """One input action, every field checked against the protocol's bounds, so
    a screen implementation is handed nothing it has to distrust. `B1751`:
    `size`, a screen other than the protocol's (the phone's), within it."""
    width, height = size or (P.SCREEN_WIDTH, P.SCREEN_HEIGHT)
    name = body.get("action")
    if name not in P.INPUT_ACTIONS:
        raise WorkstationError("bad_request", f"“action” is one of {', '.join(P.INPUT_ACTIONS)}.")
    out: Dict = {"action": name}

    def coord(key: str, limit: int, required: bool) -> None:
        v = body.get(key)
        if v is None:
            if required:
                raise WorkstationError("bad_request", f"“{name}” needs “{key}”.")
            return
        if isinstance(v, bool) or not isinstance(v, int) or not 0 <= v < limit:
            raise WorkstationError("bad_request",
                                   f"“{key}” is a pixel from 0 to {limit - 1}.")
        out[key] = v

    if name in ("click", "double_click", "triple_click", "right_click", "middle_click",
                "move", "drag", "scroll"):
        coord("x", width, True)
        coord("y", height, True)
    if name in ("mouse_down", "mouse_up"):
        coord("x", width, False)
        coord("y", height, False)
    if name == "drag":
        coord("to_x", width, True)
        coord("to_y", height, True)
    if name == "scroll":
        for k in ("dx", "dy"):
            v = body.get(k, 0)
            if isinstance(v, bool) or not isinstance(v, int) or abs(v) > P.MAX_SCROLL_CLICKS:
                raise WorkstationError("bad_request", f"“{k}” is wheel clicks, -{P.MAX_SCROLL_CLICKS} to "
                                                      f"{P.MAX_SCROLL_CLICKS}.")
            out[k] = v
        if out["dx"] == 0 and out["dy"] == 0:
            raise WorkstationError("bad_request", "A scroll needs “dx” or “dy”.")
    if name == "type":
        text = body.get("text")
        if not isinstance(text, str) or not text:
            raise WorkstationError("bad_request", "“type” needs “text”.")
        if len(text) > P.MAX_TYPE_CHARS:
            raise WorkstationError("too_large", f"At most {P.MAX_TYPE_CHARS:,} characters at a time.")
        out["text"] = text
    if name == "key":
        keys = body.get("keys")
        if not isinstance(keys, str) or not _KEYS_RE.match(keys):
            raise WorkstationError("bad_request",
                                   "“keys” is xdotool key syntax, such as “ctrl+l” or “Return”.")
        out["keys"] = keys
    if name == "wait":
        ms = body.get("ms", 1000)
        if isinstance(ms, bool) or not isinstance(ms, int) or not 0 <= ms <= P.MAX_WAIT_MS:
            raise WorkstationError("bad_request", f"“ms” is 0 to {P.MAX_WAIT_MS}.")
        out["ms"] = ms
    return out


def _os_error(e: OSError) -> WorkstationError:
    where = f" ({e.filename})" if getattr(e, "filename", None) else ""
    if isinstance(e, PermissionError):
        return WorkstationError("forbidden", f"The workstation account may not do that{where}: "
                                             f"{e.strerror or 'permission denied'}.")
    if isinstance(e, FileNotFoundError):
        return WorkstationError("not_found", f"Nothing is there{where}.")
    if isinstance(e, (IsADirectoryError, NotADirectoryError, FileExistsError)):
        return WorkstationError("bad_request", f"{e.strerror or 'That path is the wrong kind'}{where}.")
    logger.warning("filesystem error: %s", e)
    return WorkstationError("internal", f"The workstation's filesystem said: "
                                        f"{e.strerror or type(e).__name__}{where}.")


# ── `D-2026-10-31-01`: the live desktop's stream ─────────────────────────────

_WS_KEY_RE = re.compile(r"^[A-Za-z0-9+/]{22}==$")   # 16 random bytes, base64 (RFC 6455 §4.1)
_SPLICE_CHUNK = 65_536


def _close(sock) -> None:
    try:
        sock.close()
    except OSError:
        pass


def desktop_request(path: str, port: int, key: str, authorization: str) -> bytes:
    """The upgrade the daemon sends where a stream is served: KasmVNC's own
    websocket, or (from the VM backend's host) the daemon in the person's
    machine. Written here rather than forwarded, so nothing the caller sent
    reaches the server but the one value the answer has to be computed from —
    the key — and every header KasmVNC requires is present in the spelling
    it parses (websocket.c, `parse_handshake`, read at 1.5.2: Host, Origin,
    Connection, the version, the key and a subprotocol, each `Name: value`)."""
    if not _WS_KEY_RE.match(key or ""):
        raise WorkstationError("bad_request", "Sec-WebSocket-Key is not a websocket key.")
    host = f"127.0.0.1:{port}"
    return ("GET {path} HTTP/1.1\r\n"
            "Host: {host}\r\n"
            "Origin: http://{host}\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Version: 13\r\n"
            "Sec-WebSocket-Key: {key}\r\n"
            "Sec-WebSocket-Protocol: {proto}\r\n"
            "Authorization: {auth}\r\n"
            "\r\n").format(path=path, host=host, key=key, proto=P.DESKTOP_SUBPROTOCOL,
                             auth=authorization).encode("ascii")


def read_head(sock, limit: int = P.MAX_DESKTOP_HANDSHAKE_BYTES) -> Tuple[int, bytes, bytes]:
    """`(status, head, rest)`: an HTTP answer's status, its head up to and
    including the blank line, and whatever arrived after it in the same read
    (the first bytes of the stream, which belong to the caller)."""
    got = b""
    while b"\r\n\r\n" not in got:
        if len(got) > limit:
            raise WorkstationError("unavailable", "The live desktop answered with too much.")
        chunk = sock.recv(4096)
        if not chunk:
            raise WorkstationError("unavailable", "The live desktop closed the connection "
                                                  "before it answered.")
        got += chunk
    end = got.index(b"\r\n\r\n") + 4
    head, rest = got[:end], got[end:]
    try:
        status = int(head.split(b" ", 2)[1])
    except (IndexError, ValueError):
        raise WorkstationError("unavailable", "The live desktop's answer was not HTTP.")
    return status, head, rest


def splice(a, b, *, stop: Optional[threading.Event] = None) -> None:
    """Bytes both ways between two connected sockets until either side
    closes. TLS-aware: a record already decrypted sits in the TLS layer where
    `select` cannot see it, so `pending()` is asked first. A write blocks
    until the other side takes it, which carries a slow viewer's back-pressure
    to the server — KasmVNC measures it and sends less (its congestion
    control) rather than this buffering without end."""
    for sock in (a, b):
        sock.settimeout(None)
    peers = {a: b, b: a}
    while stop is None or not stop.is_set():
        ready = [s for s in (a, b) if isinstance(s, ssl.SSLSocket) and s.pending()]
        if not ready:
            try:
                ready, _, _ = select.select([a, b], [], [], 1.0)
            except (OSError, ValueError):
                return
        for sock in ready:
            try:
                data = sock.recv(_SPLICE_CHUNK)
            except ssl.SSLWantReadError:
                continue
            except OSError:
                return
            if not data:
                return
            try:
                peers[sock].sendall(data)
            except OSError:
                return


def _kill_group(proc: subprocess.Popen) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        proc.kill()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        # SIGKILL cannot be caught; a process still here is in uninterruptible
        # I/O and the kernel will reap it. The caller already reports a timeout.
        pass


# ── HTTP ──────────────────────────────────────────────────────────────────────

class Handler(BaseHTTPRequestHandler):
    server_version = f"{P.AGENT_NAME}/{VERSION}"
    sys_version = ""
    station: Workstation  # bound by `make_server`

    def handle(self) -> None:
        # `P20-07`. Over TLS the handshake happens here, on the request's own
        # thread; one that fails (a plain-HTTP caller, a client that does not
        # trust the certificate) is a line in the log, not a traceback.
        if isinstance(self.connection, ssl.SSLSocket):
            try:
                self.connection.do_handshake()
            except (ssl.SSLError, OSError) as e:
                logger.info("TLS handshake with %s failed: %s", self.client_address[0],
                            getattr(e, "reason", None) or e)
                self.close_connection = True
                return
        super().handle()

    def log_message(self, fmt, *args):  # noqa: A003
        # Never the Authorization header; the default line does not include it
        # and a new log line here must not either.
        logger.info("%s - %s", self.address_string(), fmt % args)

    def _send(self, code: int, payload: Optional[Dict]) -> None:
        body = b"" if payload is None else json.dumps(payload).encode("utf-8")
        self.send_response(code)
        if payload is not None:
            self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def _fail(self, e: WorkstationError) -> None:
        self._send(P.ERRORS[e.code], P.error_body(e.code, e.message))

    def _body(self) -> Dict:
        try:
            length = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            raise WorkstationError("bad_request", "Content-Length is not a number.")
        if length > P.MAX_BODY_BYTES:
            raise WorkstationError("too_large", "The request is larger than the workstation reads.")
        if length <= 0:
            return {}
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            raise WorkstationError("bad_request", "The request body is not JSON.")
        if not isinstance(data, dict):
            raise WorkstationError("bad_request", "The request body is a JSON object.")
        return data

    def _dispatch(self, method: str) -> None:
        parts = urlsplit(self.path)
        path = parts.path.rstrip("/")
        if "websocket" in (self.headers.get("Upgrade") or "").lower():
            # `D-2026-10-31-01`. A websocket client reads only an HTTP/1.1
            # answer, so a refusal of an upgrade — the token, the account, the
            # desktop — is spelt as one; this connection ends after it either way.
            self.protocol_version = "HTTP/1.1"
            self.close_connection = True
        authorised = self.station.authorised(self.headers.get("Authorization", ""))
        try:
            if method == "GET" and path == P.ROUTES["health"][1]:
                self._send(200, self.station.health(authorised))
                return
            if not authorised:
                # Before the route lookup, so a caller without the token cannot
                # map the routes by comparing 401 against 404.
                raise WorkstationError("unauthorized", "The workstation token is missing or wrong.")
            if method == "POST" and path == P.ROUTES["config"][1]:
                self._send(200, self.station.config(self._body()))
                return
            if method == "POST" and path == P.ROUTES["clock"][1]:  # `B984`
                self._send(200, self.station.clock(self._body()))
                return
            # Own images: the library, an upload (its bytes are the body, read
            # here in bounded chunks and never through `_body`), a removal.
            if path == P.ROUTES["own_images"][1] and method == P.ROUTES["own_images"][0]:
                self._send(200, self.station.own_images())
                return
            if path == P.ROUTES["own_image_add"][1] and method == P.ROUTES["own_image_add"][0]:
                self._own_image_add(parts.query)
                return
            image = _OWN_IMAGE_PATH_RE.match(path)
            if image and method == P.ROUTES["own_image_remove"][0]:
                self._send(200, self.station.own_image_remove(image.group("image")))
                return
            # `B959` (`P20-07`): the account itself, looked at and not made.
            bare = _ACCOUNT_PATH_RE.match(path)
            if bare and method == P.ROUTES["account"][0]:
                self._send(200, self.station.account(self.station.check_account(
                    bare.group("account"))))
                return
            m = _ROUTE_RE.match(path)
            if not m:
                raise WorkstationError("not_found", "No such workstation route.")
            account = self.station.check_account(m.group("account"))
            # The whole template, not its tail: `D-2026-11-01-01`'s
            # `browser/screen` ends in `/screen`, which is another route.
            name = next((n for n, (verb, tmpl) in P.ROUTES.items()
                         if verb == method and tmpl == "/v1/users/{account}/" + m.group("rest")),
                        None)
            if name is None:
                raise WorkstationError("not_found", "No such workstation route.")
            if name in ("desktop", "browser_screen", "phone_screen"):
                # `D-2026-10-31-01`, `D-2026-11-01-01`, `B1751`
                if "websocket" in (self.headers.get("Upgrade") or "").lower():
                    q = parse_qs(parts.query)
                    self._desktop(account, (q.get("viewer") or ["person"])[0],
                                  browser=name == "browser_screen", phone=name == "phone_screen")
                    return
                self._send(200, {"desktop": self.station.desktop,
                                 "browser_screen": self.station.browser_screen,
                                 "phone_screen": self.station.phone_screen}[name](account))
                return
            if name == "screenshot":
                q = parse_qs(parts.query)
                # `B974`: asked before a grab, not answered after one.
                shot = self.station.screenshot_unless(account, (q.get("format") or ["png"])[0],
                                                      (q.get("if_none_match") or [""])[0])
                if shot is None:
                    self._send(304, None)
                    return
                self._send(200, shot)
                return
            body = self._body()
            if name == "exec" and body.get("stream"):
                self._stream_exec(account, body)
                return
            handler = {"ensure": lambda: self.station.ensure(account),
                       "reset": lambda: self.station.reset(account),
                       "restart": lambda: self.station.restart(account),
                       "power": lambda: self.station.power(account, body),
                       "control": lambda: self.station.control(account, body),
                       "exec": lambda: self.station.exec(account, body),
                       "read": lambda: self.station.read(account, body),
                       "write": lambda: self.station.write(account, body),
                       "list": lambda: self.station.list(account, body),
                       "input": lambda: self.station.input(account, body),
                       "marks": lambda: self.station.marks(account),  # `G2`
                       "browser": lambda: self.station.browser(account, body),
                       "phone": lambda: self.station.phone(account, body),  # `B1751`
                       "names": lambda: self.station.names(account, body),
                       "network": lambda: self.station.network(account, body),
                       # `B1733`
                       "starting_point": lambda: self.station.starting_point(account, body),
                       "cpus": lambda: self.station.cpus(account, body),
                       # `code-ide` P1
                       "proc_open": lambda: self.station.proc_open(account, body),
                       "proc_read": lambda: self.station.proc_read(account, body),
                       "proc_write": lambda: self.station.proc_write(account, body),
                       "proc_resize": lambda: self.station.proc_resize(account, body),
                       "proc_close": lambda: self.station.proc_close(account, body),
                       "proc_list": lambda: self.station.proc_list(account, body),
                       "search": lambda: self.station.search(account, body),
                       "watch": lambda: self.station.watch(account, body)}.get(name)
            if handler is None:
                raise WorkstationError("not_found", "This workstation backend does not serve that route.")
            answer = handler()
            if answer is None:          # `P25-05`: a browser frame the caller has
                self._send(304, None)
                return
            self._send(200, answer)
        except WorkstationError as e:
            self._fail(e)
        except ConnectionError:
            # The caller hung up before the answer; there is nobody to tell.
            logger.info("workstation route %s: the caller went away", path)
        except OSError as e:
            # What the filesystem said, as the protocol says it: a file the
            # account may not touch is not a daemon failure.
            self._fail(_os_error(e))
        except Exception as e:  # noqa: BLE001 — the caller gets a sentence, the log gets the trace
            logger.exception("workstation route %s failed", path)
            self._fail(WorkstationError("internal", f"The workstation failed: {type(e).__name__}."))

    def _own_image_add(self, query: str) -> None:
        """`ROUTES["own_image_add"]`: the request body is the image. Only a
        declared length is read, never chunked, so the bound is checked before
        a byte is taken; a refusal before the end leaves the rest unread, so
        the connection closes after the answer either way."""
        self.close_connection = True
        if self.headers.get("Transfer-Encoding"):
            raise WorkstationError("bad_request", "An image is uploaded with Content-Length, "
                                                  "not in chunks.")
        raw = (self.headers.get("Content-Length") or "").strip()
        if not raw.isdigit():
            raise WorkstationError("bad_request", "An image upload needs Content-Length.")
        q = parse_qs(query)
        try:
            self.connection.settimeout(OWN_IMAGE_IDLE_S)
        except OSError:
            pass  # the socket's own timeout stands
        self._send(200, self.station.own_image_add(self.rfile, int(raw),
                                                   (q.get("name") or [""])[0],
                                                   (q.get("sha256") or [None])[0]))

    def _desktop(self, account: str, viewer: str, *, browser: bool = False,
                 phone: bool = False) -> None:
        """`D-2026-10-31-01`. The upgrade: checked, sent on to where the stream
        is served with that viewer's login, its `101` handed back as it came
        (its accept value is computed from the caller's own key), and then the
        two connections joined until one ends. A refusal before the `101` is
        the usual JSON error; after it the stream is all there is, so a failure
        is a line in the log and the connection's end. `D-2026-11-01-01`: with
        `browser`, the browser's screen instead of the desktop, the same way."""
        if (self.headers.get("Sec-WebSocket-Version") or "").strip() != "13":
            raise WorkstationError("bad_request", "The desktop speaks websocket version 13.")
        offered = [p.strip() for p in (self.headers.get("Sec-WebSocket-Protocol") or "").split(",")]
        if P.DESKTOP_SUBPROTOCOL not in offered:
            raise WorkstationError("bad_request", f"The desktop's stream is the "
                                                  f"“{P.DESKTOP_SUBPROTOCOL}” subprotocol.")
        key = (self.headers.get("Sec-WebSocket-Key") or "").strip()
        if not _WS_KEY_RE.match(key):
            # Before anything is opened toward the display, like the two above.
            raise WorkstationError("bad_request", "Sec-WebSocket-Key is not a websocket key.")
        upstream_of = (self.station.browser_screen_upstream if browser
                       else self.station.phone_screen_upstream if phone  # `B1751`
                       else self.station.desktop_upstream)
        what = "browser screen" if browser else "phone screen" if phone else "desktop"
        noun = ("The browser's screen" if browser else "The phone's screen" if phone
                else "The live desktop")
        with upstream_of(account, viewer) as (upstream, path, authorization):
            upstream.settimeout(30.0)
            try:
                port = upstream.getpeername()[1]
                upstream.sendall(desktop_request(path, port, key, authorization))
                status, head, rest = read_head(upstream)
            except OSError as e:
                raise WorkstationError("unavailable", f"{noun} did not answer ({e}).")
            if status != 101:
                logger.warning("%s for %s: the stream answered %s", what, account, status)
                raise WorkstationError("unavailable", f"{noun} refused the connection "
                                                      f"(HTTP {status}). Reset the workstation if "
                                                      "this keeps happening.")
            self.close_connection = True
            try:
                self.wfile.write(head + rest)
                self.wfile.flush()
                logger.info("%s for %s: %s viewer connected", what, account, viewer)
                splice(self.connection, upstream)
            except OSError as e:
                logger.info("%s for %s: the stream ended (%s)", what, account, e)
            finally:
                logger.info("%s for %s: %s viewer gone", what, account, viewer)

    def _stream_exec(self, account: str, body: Dict) -> None:
        # Validated before the 200, so a bad request is still a plain error.
        prepared = self.station._exec_prepare(account, body)
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Connection", "close")
        self.end_headers()
        lock = threading.Lock()

        def line(obj: Dict) -> None:
            with lock:
                self.wfile.write(json.dumps(obj).encode("utf-8") + b"\n")
                self.wfile.flush()

        try:
            result = self.station.exec(account, body, prepared=prepared,
                                       on_chunk=lambda kind, data: line({"type": kind, "data": data}),
                                       caller_gone=self._caller_gone)
            line({"type": "exit", **result})
        except WorkstationError as e:
            line({"type": "exit", **P.error_body(e.code, e.message), "exit_code": 1})
        except (BrokenPipeError, ConnectionResetError):
            logger.info("exec stream closed by the caller")

    def _caller_gone(self) -> bool:
        """Whether the caller closed its end. Nothing more is ever sent on an
        exec stream's request side, so a readable socket that reads as empty
        is the caller hanging up — seen without writing anything to it."""
        try:
            ready, _, _ = select.select([self.connection], [], [], 0)
            if not ready:
                return False
            if isinstance(self.connection, ssl.SSLSocket):
                # `P20-07`. Over TLS a hang-up arrives as a close_notify record
                # and then the end of the stream, and neither can be peeked
                # through the TLS layer. Nothing is ever sent after the
                # request, so anything readable at all is the caller going.
                return True
            return self.connection.recv(1, socket.MSG_PEEK) == b""
        except (OSError, ValueError):
            return True

    def do_GET(self) -> None:  # noqa: N802
        self._dispatch("GET")

    def do_POST(self) -> None:  # noqa: N802
        self._dispatch("POST")

    def do_PUT(self) -> None:  # noqa: N802 — own images: an upload
        # Whatever it answers, the body may be left unread: never read it as
        # the next request on this connection.
        self.close_connection = True
        self._dispatch("PUT")

    def do_DELETE(self) -> None:  # noqa: N802 — own images: a removal
        self._dispatch("DELETE")


def make_server(system: System, token: str, *, bind: str = "0.0.0.0",
                port: int = P.DEFAULT_PORT, tls: Optional["ssl.SSLContext"] = None,
                station: Optional[Workstation] = None) -> ThreadingHTTPServer:
    """`P20-07` added two optional keywords. `tls` serves HTTPS from that
    context (`server_context`); `station` answers with a `Workstation` other
    than the plain one — the VM backend's host forwards every route to the
    person's own machine through this same HTTP layer (`workstation/vm.py`),
    so the token check, the bounds and the error shapes are this file's, once."""
    station = station if station is not None else Workstation(system, token)
    handler = type("BoundHandler", (Handler,), {"station": station})
    httpd = ThreadingHTTPServer((bind, port), handler)
    httpd.daemon_threads = True
    if tls is not None:
        # The handshake waits for the request's own thread (`do_handshake_on_
        # connect=False`), so one slow or plain-HTTP caller cannot hold up
        # `accept` for everyone else.
        httpd.socket = tls.wrap_socket(httpd.socket, server_side=True,
                                       do_handshake_on_connect=False)
    httpd.station = station  # type: ignore[attr-defined]
    return httpd


def server_context(cert: Path, key: Path) -> "ssl.SSLContext":
    """A TLS server context from a certificate and its key (`P20-07`): TLS 1.3
    (`P.TLS_MINIMUM`, `B2628`, for the post-quantum key exchange), the
    standard library's defaults otherwise. A file that will not load is a
    sentence, not a trace."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = P.TLS_MINIMUM
    try:
        ctx.load_cert_chain(str(cert), str(key))
    except (OSError, ssl.SSLError) as e:
        raise WorkstationError("unavailable", f"The TLS certificate or key could not be loaded "
                                              f"({cert}, {key}): {e}.")
    return ctx


__all__ = ["Handler", "NoScreen", "Screen", "SingleUserSystem", "System", "VERSION",
           "Workstation", "WorkstationError", "bearer", "load_or_create_token",
           "make_server", "mint_token", "server_context",
           "FRAME_TRUST_S",  # `B974`, added
           "desktop_request", "read_head", "splice"]  # `D-2026-10-31-01`, added
