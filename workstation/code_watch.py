# SPDX-License-Identifier: AGPL-3.0-or-later
"""What changed under a folder, for the Code surface (`code-ide` P1,
`protocol.ROUTES["watch"]`).

The editor shows files the agent and the terminal change under it: an open
tab reloads, the file tree adds and drops entries. Asking the folder every
second would read every name in it every second; the kernel's inotify says
what changed instead, through libc, with nothing to install.

A watch is a folder's numbered list of changes. A caller asks for what came
after the number it holds and gets the next number back — the same shape as
a process's output (`code_procs`), so the VM backend forwards it as plain
requests. inotify watches one folder at a time, so a watch adds one per
folder under its root as they appear, up to `WATCH_MAX_DIRS`, and never
descends into `.git` or the usual dependency and build folders. Changes the
list cannot hold, or the kernel dropped, are "overflow": the caller reads the
folder again rather than trust a list with a hole in it.

A system without inotify answers "available": false, and the editor reads the
folder when it is shown instead.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import errno
import logging
import os
import select
import struct
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from workstation import protocol as P

logger = logging.getLogger("pantheon.workstation")

_IN_MODIFY = 0x00000002
_IN_ATTRIB = 0x00000004
_IN_CLOSE_WRITE = 0x00000008
_IN_MOVED_FROM = 0x00000040
_IN_MOVED_TO = 0x00000080
_IN_CREATE = 0x00000100
_IN_DELETE = 0x00000200
_IN_DELETE_SELF = 0x00000400
_IN_MOVE_SELF = 0x00000800
_IN_Q_OVERFLOW = 0x00004000
_IN_IGNORED = 0x00008000
_IN_ISDIR = 0x40000000
_IN_ONLYDIR = 0x01000000
_IN_NONBLOCK = 0o4000
_IN_CLOEXEC = 0o2000000
_MASK = (_IN_MODIFY | _IN_CLOSE_WRITE | _IN_MOVED_FROM | _IN_MOVED_TO | _IN_CREATE
         | _IN_DELETE | _IN_DELETE_SELF | _IN_MOVE_SELF | _IN_ONLYDIR | _IN_ATTRIB)
_EVENT = struct.Struct("iIII")
_SKIP_DIRS = frozenset({".git", "node_modules", "__pycache__", ".venv", "venv", ".tox",
                        ".mypy_cache", ".pytest_cache", ".next", "target"})
# A watch nobody has asked about for this long is closed.
IDLE_S = 300.0

_libc = None


def _lib():
    global _libc
    if _libc is None:
        name = ctypes.util.find_library("c") or "libc.so.6"
        try:
            lib = ctypes.CDLL(name, use_errno=True)
            lib.inotify_init1  # noqa: B018 — present, or the AttributeError below
            lib.inotify_add_watch.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
            _libc = lib
        except (OSError, AttributeError):
            _libc = False
    return _libc or None


def available() -> bool:
    return _lib() is not None


class Watch:
    def __init__(self, account: str, root: Path):
        lib = _lib()
        if lib is None:
            raise OSError(errno.ENOSYS, "inotify is not available")
        self.account = account
        self.root = root
        self.fd = lib.inotify_init1(_IN_NONBLOCK | _IN_CLOEXEC)
        if self.fd < 0:
            raise OSError(ctypes.get_errno(), "inotify_init1 failed")
        self.dirs: Dict[int, Path] = {}
        self.events: List[Dict] = []
        self.base = 0            # the seq of events[0]
        self.overflow_before = 0  # every seq below this was lost
        self.handed = 0           # every seq below this has been read by someone
        self.changed = threading.Condition()
        self.last_asked = time.monotonic()
        self.closed = False
        self._add_tree(root)
        self.thread = threading.Thread(target=self._pump, daemon=True)
        self.thread.start()

    @property
    def next(self) -> int:
        return self.base + len(self.events)

    def _add(self, folder: Path) -> None:
        if len(self.dirs) >= P.WATCH_MAX_DIRS:
            self._lost()
            return
        wd = _lib().inotify_add_watch(self.fd, os.fsencode(str(folder)), _MASK)
        if wd >= 0:
            self.dirs[wd] = folder

    def _add_tree(self, top: Path) -> None:
        self._add(top)
        for here, dirs, _ in os.walk(top):
            dirs[:] = [d for d in dirs if d not in _SKIP_DIRS]
            for d in dirs:
                self._add(Path(here) / d)

    def _lost(self) -> None:
        with self.changed:
            self.overflow_before = self.next + 1
            self._push("", "modified")

    def _push(self, rel: str, kind: str) -> None:
        # Called with `changed` held.
        if (self.events and self.events[-1]["path"] == rel and self.events[-1]["kind"] == kind
                and self.events[-1]["seq"] >= self.handed):
            return  # a write in several chunks is one change, until someone has read it
        self.events.append({"seq": self.next, "path": rel, "kind": kind})
        over = len(self.events) - P.WATCH_MAX_EVENTS
        if over > 0:
            del self.events[:over]
            self.base += over
            self.overflow_before = max(self.overflow_before, self.base)
        self.changed.notify_all()

    def _pump(self) -> None:
        # The descriptor is closed here, by the only thread that reads it, so
        # a number the kernel hands out again cannot be read by a watch that
        # was closed while it waited.
        try:
            self._pump_until_closed()
        finally:
            try:
                os.close(self.fd)
            except OSError:
                pass  # already closed

    def _pump_until_closed(self) -> None:
        poller = select.poll()  # not `select`: a busy daemon's fds pass 1024
        poller.register(self.fd, select.POLLIN)
        while not self.closed:
            try:
                ready = poller.poll(250)
            except (OSError, ValueError):
                return
            if self.closed:
                return
            if not ready:
                if time.monotonic() - self.last_asked > IDLE_S:
                    self.close()
                    return
                continue
            try:
                blob = os.read(self.fd, 65536)
            except BlockingIOError:
                continue
            except OSError:
                return
            try:
                self._handle(blob)
            except Exception:  # noqa: BLE001 — a bad event must not end the watch
                logger.exception("watch of %s: an event could not be read", self.root)
                with self.changed:
                    self.overflow_before = self.next + 1
                    self._push("", "modified")

    def _handle(self, blob: bytes) -> None:
        i = 0
        new_dirs: List[Path] = []
        with self.changed:
            while i + _EVENT.size <= len(blob):
                wd, mask, _cookie, length = _EVENT.unpack_from(blob, i)
                name = blob[i + _EVENT.size:i + _EVENT.size + length].rstrip(b"\0")
                i += _EVENT.size + length
                if mask & _IN_Q_OVERFLOW:
                    self.overflow_before = self.next + 1
                    self._push("", "modified")
                    continue
                if mask & _IN_IGNORED:
                    self.dirs.pop(wd, None)
                    continue
                folder = self.dirs.get(wd)
                if folder is None:
                    continue
                path = folder / os.fsdecode(name) if name else folder
                try:
                    rel = path.relative_to(self.root).as_posix()
                except ValueError:
                    continue
                rel = "" if rel == "." else rel
                if mask & (_IN_CREATE | _IN_MOVED_TO):
                    kind = "created"
                    if mask & _IN_ISDIR and path.name not in _SKIP_DIRS:
                        new_dirs.append(path)
                elif mask & (_IN_DELETE | _IN_MOVED_FROM | _IN_DELETE_SELF | _IN_MOVE_SELF):
                    kind = "deleted"
                else:
                    kind = "modified"
                if mask & (_IN_DELETE_SELF | _IN_MOVE_SELF) and name:
                    continue
                self._push(rel, kind)
        for d in new_dirs:
            # Outside the lock: a new folder full of files is walked, and
            # anything made in it before its watch is said as created.
            try:
                self._add_tree(d)
                with self.changed:
                    for here, dirs, files in os.walk(d):
                        dirs[:] = [x for x in dirs if x not in _SKIP_DIRS]
                        for name in [*dirs, *files]:
                            rel = (Path(here) / name).relative_to(self.root).as_posix()
                            self._push(rel, "created")
            except OSError:
                pass  # gone again before it could be watched; its delete is on the list

    def read(self, since: Optional[int], wait_ms: int) -> Dict:
        self.last_asked = time.monotonic()
        deadline = time.monotonic() + wait_ms / 1000
        with self.changed:
            start = self.next if since is None else since
            while self.next <= start and not self.closed:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.changed.wait(left)
            overflow = start < self.overflow_before or start < self.base
            first = max(start, self.base) - self.base
            events = [dict(e) for e in self.events[first:] if e["path"]]
            self.handed = max(self.handed, self.next)
            return {"events": events, "next": self.next, "overflow": overflow}

    def close(self) -> None:
        if self.closed:
            return
        self.closed = True  # the pump closes the descriptor (`_pump`)
        with self.changed:
            self.changed.notify_all()


class Watches:
    """Every account's watches, one per folder per account."""

    def __init__(self):
        self._lock = threading.Lock()
        self._table: Dict[Tuple[str, str], Watch] = {}

    def watch(self, account: str, root: Path, since, wait_ms) -> Dict:
        if since is not None and (isinstance(since, bool) or not isinstance(since, int)
                                  or since < 0):
            raise ValueError("“since” is a number from 0.")
        if wait_ms is None:
            wait = 0
        elif isinstance(wait_ms, bool) or not isinstance(wait_ms, (int, float)):
            raise ValueError("“wait_ms” is a number.")
        else:
            wait = max(0, min(int(wait_ms), P.PROC_MAX_WAIT_MS))
        if not available():
            return {"path": str(root), "available": False, "events": [], "next": 0,
                    "overflow": False}
        key = (account, str(root))
        with self._lock:
            w = self._table.get(key)
            if w is not None and w.closed:
                self._table.pop(key, None)
                w = None
            fresh = w is None
            if fresh:
                mine = [k for k, v in self._table.items() if k[0] == account]
                if len(mine) >= P.WATCH_MAX_PER_ACCOUNT:
                    oldest = min(mine, key=lambda k: self._table[k].last_asked)
                    self._table.pop(oldest).close()
                w = Watch(account, root)
                self._table[key] = w
        # A caller holding a number from a watch that has since closed and
        # been made again cannot trust it: everything before now is unknown.
        if fresh and since is not None and since > 0:
            out = w.read(None, 0)
            out["overflow"] = True
        else:
            out = w.read(since, wait)
        return {"path": str(root), "available": True, **out}

    def close_account(self, account: str) -> None:
        with self._lock:
            keys = [k for k in self._table if k[0] == account]
            gone = [self._table.pop(k) for k in keys]
        for w in gone:
            w.close()

    def stop_all(self) -> None:
        with self._lock:
            gone = list(self._table.values())
            self._table.clear()
        for w in gone:
            w.close()


__all__ = ["Watch", "Watches", "available"]
