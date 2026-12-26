# SPDX-License-Identifier: AGPL-3.0-or-later
"""A JSON store that several writers share keeps every writer's change.

`core.atomic_io` makes one write whole. It says nothing about the read that
came before it: `s = load(); s[k] = v; save(s)` run twice at once writes the
second caller's copy over the first caller's change, atomically. The settings,
everybody's preferences and everybody's memories are each one file with twenty
or more such callers, on the event loop, on worker threads and (the Brain's MCP
server, or another copy of Pantheon on the same data directory) in another
process, and some hold what they read across a model call.

Two parts, and a store uses both at its one save:

* `holding(path)`: one writer at a time, across threads and processes.
* `merged(as_read, mine, now)`: only what the caller changed since it read is
  put onto the file as it is now.

`Read` and `ReadList` carry what was read beside the working copy, so a caller
goes on writing `s = load(); s[k] = v; save(s)` and need not know.
"""
from __future__ import annotations

import functools
import os
import threading
import uuid
from contextlib import contextmanager
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from core.platform_compat import safe_chmod

try:  # POSIX; Windows runs one copy, and keeps the thread half
    import fcntl
except ImportError:  # pragma: no cover - Windows
    fcntl = None


class _Hold:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.depth = 0
        self.fd: Optional[int] = None


_holds: Dict[str, _Hold] = {}
_holds_guard = threading.Lock()


@contextmanager
def holding(path: Any) -> Iterator[None]:
    """Hold the store at *path* for a read, a change and a write. The same
    thread may hold it again inside; everyone else, in this process or another
    on the same files, waits. Never hold it across an `await`, a model call or
    the network: read, let go, and let `merged` place the change.

    The lock is a file beside the store (`<path>.lock`), because the store
    itself is replaced on every write. Where none can be made (a read-only
    directory) the thread half still holds and the write says why it fails."""
    key = os.path.abspath(os.fspath(path))
    with _holds_guard:
        hold = _holds.setdefault(key, _Hold())
    with hold.lock:
        hold.depth += 1
        try:
            if hold.depth == 1 and fcntl is not None:
                hold.fd = _locked_file(key + ".lock")
            yield
        finally:
            hold.depth -= 1
            if hold.depth == 0 and hold.fd is not None:
                fd, hold.fd = hold.fd, None
                os.close(fd)      # closing it lets the lock go


def holds(store: Callable[..., Any]) -> Callable:
    """A function that reads a store, changes it and saves it, one call at a
    time. *store* is given the call's own arguments and answers the path."""
    def around(fn: Callable) -> Callable:
        @functools.wraps(fn)
        def held(*args: Any, **kwargs: Any) -> Any:
            with holding(store(*args, **kwargs)):
                return fn(*args, **kwargs)
        return held
    return around


def _locked_file(path: str) -> Optional[int]:
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_CLOEXEC", 0), 0o600)
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
    except OSError:               # a filesystem without locks
        os.close(fd)
        return None
    return fd


def first_key(path: Any, make: Callable[[], bytes]) -> Tuple[bytes, bool]:
    """A key file read, or made the first time. Copies of Pantheon starting
    together on an empty data directory, or two threads saving the first
    secret, each made a key and the last one written stayed, so what the others
    had sealed could not be opened again. Answers the key and whether this
    call made it. The file is whole before it is there, and the owner's alone."""
    path = os.path.abspath(os.fspath(path))
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with holding(path):
        try:
            with open(path, "rb") as f:
                return f.read(), False
        except FileNotFoundError:
            pass  # the first time: made below
        key, tmp = make(), f"{path}.tmp.{uuid.uuid4().hex}"
        try:
            with open(tmp, "wb", opener=lambda p, flags: os.open(p, flags, 0o600)) as f:
                f.write(key)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            try:
                os.unlink(tmp)
            except OSError:
                pass  # it became the file
        safe_chmod(path, 0o600)
        return key, True


def file_stamp(path: Any):
    """What says a file changed: its modification time, size and inode (a
    rename over it is a new inode). None when it is not there."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


class Read(dict):
    """A dict a store handed out, with what it held when read (`as_read`,
    never changed by anybody)."""

    as_read: Optional[dict] = None


class ReadList(list):
    """`Read` for a store that is a list of records with an `id` each. Change
    it in place (`entries[:] = kept`), so it still knows what was read."""

    as_read: Any = None


_GONE = object()


def merged(as_read: Any, mine: Any, now: Any) -> Any:
    """What the store should hold: *now*, with the changes *mine* made to
    *as_read*. Dicts are merged key by key, all the way down, and lists of
    records by their `id`; any other value the caller changed is the caller's.
    What another writer removed stays removed, even if this one changed it."""
    if isinstance(as_read, dict) and isinstance(mine, dict) and isinstance(now, dict):
        out = {}
        for key in [*now, *(k for k in mine if k not in now)]:
            kept = _one(as_read.get(key, _GONE), mine.get(key, _GONE), now.get(key, _GONE))
            if kept is not _GONE:
                out[key] = kept
        return out
    return now if mine == as_read else mine


def _one(was: Any, ours: Any, theirs: Any) -> Any:
    if ours is _GONE:
        return theirs if was is _GONE else _GONE
    if was is not _GONE and theirs is _GONE:
        return _GONE
    if theirs is _GONE:
        return ours
    if was is _GONE:              # both added it since
        both = isinstance(ours, dict) and isinstance(theirs, dict)
        return merged({}, ours, theirs) if both else ours
    return merged(was, ours, theirs)


def merged_records(as_read: List[dict], mine: List[dict], now: List[dict]) -> List[dict]:
    """`merged` for a list of records with an `id`: in this caller's order,
    then whatever others added since."""
    was = {r.get("id"): r for r in as_read}
    theirs = {r.get("id"): r for r in now}
    out, placed = [], set()
    for record in mine:
        rid = record.get("id")
        kept = _one(was.get(rid, _GONE), record, theirs.get(rid, _GONE))
        placed.add(rid)
        if kept is not _GONE:
            out.append(kept)
    out.extend(r for r in now if r.get("id") not in placed and r.get("id") not in was)
    return out
