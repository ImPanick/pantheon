# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2503`. A browser a crash left running is stopped at the next start.

Pantheon's own browsers (`src/local_browser.py`) are Firefox processes it
starts, each in a session of its own, on a profile under
`DATA_DIR/browser/<account>/.pantheon/browser`. A clean stop stops them
(`LocalBrowsers.stop_all`, from the app's shutdown hook and from `atexit`). A
crash, a `kill -9` or a power cut on a desktop install does not: Firefox keeps
running with nobody driving it, holding a few hundred megabytes and its profile
lock, and the next start finds the profile "already in use".

At start-up, before any browser is opened, `stop_left_behind` looks in each
profile for the `lock` Firefox leaves there, which names its process
(`127.0.0.1:+<pid>`, on Linux and macOS), and stops that process when all of
these hold:

- it is running, and its command line names that very profile, so a number
  the system has since given to another program is never touched;
- no live Pantheon holds it: its parent is gone, or is the system's init, or is
  not a Python process.

It sends the process group a stop and, if it is still there after a few
seconds, a kill. A lock that names no live process is Firefox's own to clear,
and is left. Windows' lock names no process, so nothing is looked at there.
"""
from __future__ import annotations

import logging
import os
import re
import signal
import subprocess
import time
from pathlib import Path
from typing import List, Optional

logger = logging.getLogger(__name__)

WAIT_S = 5.0
_LOCK_RE = re.compile(r"\+(\d+)$")


def _profiles(root: Path) -> List[Path]:
    from workstation.browser import PROFILE_DIR
    try:
        accounts = sorted(p for p in root.iterdir() if p.is_dir())
    except OSError:
        return []
    return [a / PROFILE_DIR for a in accounts if (a / PROFILE_DIR).is_dir()]


def lock_pid(profile: Path) -> Optional[int]:
    """The process Firefox's `lock` in `profile` names, or None."""
    try:
        target = os.readlink(profile / "lock")
    except (OSError, NotImplementedError, AttributeError):
        return None
    m = _LOCK_RE.search(target)
    return int(m.group(1)) if m else None


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    if os.path.exists(f"/proc/{pid}/stat"):
        try:   # a zombie has exited; nothing is left to stop
            return Path(f"/proc/{pid}/stat").read_text().split(")")[-1].split()[0] != "Z"
        except (OSError, IndexError):
            return True
    return True


def _ps(pid: int, field: str) -> Optional[str]:
    try:
        out = subprocess.run(["ps", "-o", f"{field}=", "-p", str(pid)], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.SubprocessError):
        return None
    return out.stdout.strip() or None


def command_line(pid: int) -> Optional[str]:
    try:
        raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip() or None
    except OSError:
        return _ps(pid, "command")


def parent_of(pid: int) -> Optional[int]:
    try:
        for line in Path(f"/proc/{pid}/status").read_text().splitlines():
            if line.startswith("PPid:"):
                return int(line.split()[1])
    except (OSError, ValueError, IndexError):
        pass  # no /proc here (macOS) or the process just went: ask ps instead
    said = _ps(pid, "ppid")
    try:
        return int(said) if said else None
    except ValueError:
        return None


def held_by_a_live_pantheon(pid: int) -> bool:
    parent = parent_of(pid)
    if not parent or parent == 1 or parent == pid or not _alive(parent):
        return False
    return "python" in (command_line(parent) or "").lower()


def _signal(pid: int, sig: int) -> None:
    try:
        group = os.getpgid(pid) if hasattr(os, "getpgid") else None
        if group is not None and group == pid and group != os.getpgrp():
            os.killpg(group, sig)
        else:
            os.kill(pid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass  # already gone, or not ours to stop: either way nothing is left to do


def _stop(pid: int, wait_s: float) -> None:
    _signal(pid, signal.SIGTERM)
    end = time.monotonic() + wait_s
    while time.monotonic() < end:
        if not _alive(pid):
            return
        time.sleep(0.1)
    _signal(pid, getattr(signal, "SIGKILL", signal.SIGTERM))


def stop_left_behind(root: Optional[Path] = None, *, wait_s: float = WAIT_S) -> List[str]:
    """Stop every Pantheon browser a previous process left running; answer the
    accounts whose browser was stopped."""
    if os.name == "nt":
        return []
    if root is None:
        from src.constants import DATA_DIR
        from src.local_browser import PROFILE_ROOT_NAME
        root = Path(DATA_DIR) / PROFILE_ROOT_NAME
    stopped: List[str] = []
    for profile in _profiles(Path(root)):
        pid = lock_pid(profile)
        if pid is None or pid == os.getpid() or not _alive(pid):
            continue
        cmd = command_line(pid) or ""
        if str(profile) not in cmd:
            continue
        if held_by_a_live_pantheon(pid):
            continue
        _stop(pid, wait_s)
        account = profile.relative_to(root).parts[0]
        stopped.append(account)
        logger.info("Stopped a browser a previous run left behind (account %s, process %d)",
                    account, pid)
    return stopped
