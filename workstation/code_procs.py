# SPDX-License-Identifier: AGPL-3.0-or-later
"""Long-lived processes an account owns: the Code surface's terminals, and the
language servers and debug adapters it runs later (`code-ide` P1,
`protocol.ROUTES["proc_open"]`).

`exec` runs a command to its end and answers once. A terminal never ends on
its own, and a language server speaks for as long as the editor is open, so
these are a second kind of process: started, written to, read from by offset,
and closed — each a few small requests, which the VM backend's host forwards
to a person's own machine the way it forwards everything else (no stream of
its own to relay).

**Output is a ring, read by offset.** Every byte a process writes gets an
absolute offset. The daemon keeps the last `PROC_RING_BYTES` of it; a reader
asks for what is past the offset it holds and gets the next one back. A page
that reloads, or a connection that drops, asks again from where it was and
loses nothing the ring still holds; when the ring has passed it, the answer
says "dropped" and starts at the oldest byte kept.

**One account's processes are that account's.** They run as the account (the
backend's `run_as`, like `exec`), are found only under the account that
opened them, and another account asking for one gets `not_found` — the same
answer as an id that never existed, so nothing can be learnt by guessing.
"""
from __future__ import annotations

import base64
import binascii
import fcntl
import os
import secrets
import signal
import struct
import subprocess
import termios
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from workstation import protocol as P


class ProcError(Exception):
    """A refusal in `protocol.ERRORS`' words; the daemon turns it into its own
    `WorkstationError` (this module does not import the daemon)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _Ring:
    """The last `cap` bytes of a stream, each with its absolute offset."""

    def __init__(self, cap: int):
        self.cap = cap
        self.data = bytearray()
        self.base = 0          # the offset of data[0]

    @property
    def end(self) -> int:
        return self.base + len(self.data)

    def add(self, chunk: bytes) -> None:
        self.data += chunk
        over = len(self.data) - self.cap
        if over > 0:
            del self.data[:over]
            self.base += over

    def since(self, offset: int, limit: int) -> Tuple[bytes, int, bool]:
        """`(data, the offset it starts at, dropped)`."""
        dropped = offset < self.base
        start = max(offset, self.base)
        if start >= self.end:
            return b"", self.end, dropped
        i = start - self.base
        return bytes(self.data[i:i + limit]), start, dropped


def _winsize(fd: int, cols: int, rows: int) -> None:
    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _take_terminal() -> None:  # pragma: no cover - runs in the child, after fork
    # `start_new_session` made the child a session leader; its stdin is the
    # pty's slave side, which this makes the session's controlling terminal, so
    # Ctrl-C reaches the foreground job and the shell has job control.
    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


class Proc:
    def __init__(self, account: str, kind: str, argv: List[str], cwd: Path, title: str,
                 cols: int, rows: int):
        self.id = secrets.token_hex(8)
        self.account = account
        self.kind = kind
        self.argv = argv
        self.cwd = cwd
        self.title = title
        self.cols = cols
        self.rows = rows
        self.started = time.time()
        self.out = _Ring(P.PROC_RING_BYTES)
        self.err = _Ring(P.PROC_RING_BYTES // 4)
        self.changed = threading.Condition()
        self.proc: Optional[subprocess.Popen] = None
        self.master: Optional[int] = None
        self.exit_code: Optional[int] = None
        self.write_lock = threading.Lock()

    @property
    def running(self) -> bool:
        return self.exit_code is None

    def describe(self) -> Dict:
        return {"id": self.id, "kind": self.kind, "title": self.title, "argv": list(self.argv),
                "cwd": str(self.cwd), "pid": self.proc.pid if self.proc else None,
                "running": self.running, "exit_code": self.exit_code,
                "cols": self.cols if self.kind == "pty" else None,
                "rows": self.rows if self.kind == "pty" else None,
                "started": self.started, "next": self.out.end}

    # -- the process's side ----------------------------------------------------

    def _pump_fd(self, fd: int, ring: _Ring) -> None:
        while True:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                # EIO is a pty whose last writer closed: the shell exited.
                break
            if not chunk:
                break
            with self.changed:
                ring.add(chunk)
                self.changed.notify_all()

    def _pump_stream(self, stream, ring: _Ring) -> None:
        for chunk in iter(lambda: stream.read1(65536), b""):
            with self.changed:
                ring.add(chunk)
                self.changed.notify_all()

    def _reap(self, readers: List[threading.Thread]) -> None:
        assert self.proc is not None
        code = self.proc.wait()
        for t in readers:
            t.join(timeout=2)
        with self.write_lock:  # never closed under a write, which could then
            if self.master is not None:  # reach whatever reuses the number
                try:
                    os.close(self.master)
                except OSError:
                    pass  # already closed
                self.master = None
        with self.changed:
            self.exit_code = code
            self.changed.notify_all()

    def start(self, launch: List[str], env: Dict[str, str]) -> None:
        if self.kind == "pty":
            master, slave = os.openpty()
            _winsize(slave, self.cols, self.rows)
            try:
                self.proc = subprocess.Popen(
                    launch, cwd=str(self.cwd), env=env, stdin=slave, stdout=slave,
                    stderr=slave, start_new_session=True, preexec_fn=_take_terminal,
                    close_fds=True)
            except OSError:
                os.close(master)
                raise
            finally:
                os.close(slave)
            self.master = master
            readers = [threading.Thread(target=self._pump_fd, args=(master, self.out),
                                        daemon=True)]
        else:
            self.proc = subprocess.Popen(
                launch, cwd=str(self.cwd), env=env, stdin=subprocess.PIPE,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
            readers = [threading.Thread(target=self._pump_stream, args=(self.proc.stdout, self.out),
                                        daemon=True),
                       threading.Thread(target=self._pump_stream, args=(self.proc.stderr, self.err),
                                        daemon=True)]
        for t in readers:
            t.start()
        threading.Thread(target=self._reap, args=(readers,), daemon=True).start()

    # -- the caller's side -------------------------------------------------------

    def read(self, since: Optional[int], stream: str, wait_ms: int, max_bytes: int) -> Dict:
        ring = self.err if stream == "err" else self.out
        deadline = time.monotonic() + wait_ms / 1000
        with self.changed:
            offset = ring.end if since is None else since
            while ring.end <= offset and self.running:
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self.changed.wait(left)
            data, start, dropped = ring.since(offset, max_bytes)
            running, code = self.running, self.exit_code
        return {"id": self.id, "data_b64": base64.b64encode(data).decode(), "offset": start,
                "next": start + len(data), "dropped": dropped, "running": running,
                "exit_code": code}

    def write(self, data: bytes) -> int:
        if not self.running:
            raise ProcError("bad_request", "That process has ended.")
        with self.write_lock:
            try:
                if self.kind == "pty":
                    if self.master is None:
                        raise ProcError("bad_request", "That process has ended.")
                    view = memoryview(data)
                    while view:
                        n = os.write(self.master, view)
                        view = view[n:]
                else:
                    assert self.proc is not None and self.proc.stdin is not None
                    self.proc.stdin.write(data)
                    self.proc.stdin.flush()
            except (BrokenPipeError, OSError) as e:
                if isinstance(e, ProcError):
                    raise
                raise ProcError("bad_request", "That process is no longer reading its input.")
        return len(data)

    def resize(self, cols: int, rows: int) -> None:
        if self.kind != "pty":
            raise ProcError("bad_request", "Only a terminal (“pty”) has a size.")
        with self.write_lock:
            if self.master is None:
                raise ProcError("bad_request", "That process has ended.")
            _winsize(self.master, cols, rows)
        self.cols, self.rows = cols, rows
        # The kernel sends SIGWINCH to the terminal's foreground group itself.

    def kill(self) -> None:
        if self.proc is None or not self.running:
            return
        try:
            os.killpg(self.proc.pid, signal.SIGHUP)
        except (ProcessLookupError, PermissionError):
            pass  # already gone
        try:
            self.proc.wait(timeout=2)
            return
        except subprocess.TimeoutExpired:
            pass  # it ignored the hang-up; SIGKILL below cannot be ignored
        try:
            os.killpg(self.proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            self.proc.kill()
        try:
            self.proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            # Uninterruptible I/O; the kernel reaps it. The table forgets it now.
            pass


def _int_in(value, default: int, low: int, high: int, name: str) -> int:
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ProcError("bad_request", f"“{name}” is a number.")
    return max(low, min(int(value), high))


class Procs:
    """Every account's processes, in one table, each found only under its own
    account. `prepare(account, cwd)` is the daemon's: it makes the account
    ready and answers `(argv prefix, environment, resolved cwd)` exactly as
    `exec` runs a command (`agentd.Workstation._proc_prepare`)."""

    def __init__(self, prepare: Callable[[str, Optional[str]], Tuple[List[str], Dict[str, str], Path]]):
        self._prepare = prepare
        self._lock = threading.Lock()
        self._table: Dict[str, Proc] = {}

    def _get(self, account: str, pid) -> Proc:
        if not isinstance(pid, str):
            raise ProcError("bad_request", "“id” names a process.")
        with self._lock:
            proc = self._table.get(pid)
        if proc is None or proc.account != account:
            raise ProcError("not_found", "There is no such process in your workstation.")
        return proc

    def _mine(self, account: str) -> List[Proc]:
        with self._lock:
            return [p for p in self._table.values() if p.account == account]

    def open(self, account: str, body: Dict) -> Dict:
        kind = body.get("kind") or "pty"
        if kind not in P.PROC_KINDS:
            raise ProcError("bad_request", f"“kind” is one of {', '.join(P.PROC_KINDS)}.")
        argv = body.get("argv")
        command = body.get("command")
        if argv is not None and command is not None:
            raise ProcError("bad_request", "Give “argv” or “command”, not both.")
        if argv is not None:
            if (not isinstance(argv, list) or not argv or len(argv) > P.PROC_MAX_ARGV
                    or not all(isinstance(a, str) and "\x00" not in a for a in argv)):
                raise ProcError("bad_request", f"“argv” is a list of 1 to {P.PROC_MAX_ARGV} "
                                               "words of text.")
            run = list(argv)
        elif command is not None:
            if not isinstance(command, str) or not command.strip() or "\x00" in command:
                raise ProcError("bad_request", "“command” is the text to run.")
            run = ["bash", "-lc", command]
        elif kind == "pty":
            run = ["bash", "-l"]
        else:
            raise ProcError("bad_request", "A “pipe” process needs “argv” or “command”.")
        env_in = body.get("env") or {}
        if not isinstance(env_in, dict) or not all(
                isinstance(k, str) and k and "=" not in k and "\x00" not in k
                and isinstance(v, str) and "\x00" not in v for k, v in env_in.items()):
            raise ProcError("bad_request", "“env” maps variable names to text.")
        cols = _int_in(body.get("cols"), 80, 2, P.PROC_MAX_COLS, "cols")
        rows = _int_in(body.get("rows"), 24, 2, P.PROC_MAX_ROWS, "rows")
        title = body.get("title")
        if title is not None and not isinstance(title, str):
            raise ProcError("bad_request", "“title” is text.")
        mine = self._mine(account)
        if len(mine) >= P.PROC_MAX_PER_ACCOUNT:
            ended = sorted((p for p in mine if not p.running), key=lambda p: p.started)
            if not ended:
                raise ProcError("busy", f"Your workstation already has {P.PROC_MAX_PER_ACCOUNT} "
                                        "processes open. Close one first.")
            self._forget(ended[0])
        prefix, env, cwd = self._prepare(account, body.get("cwd"))
        env = {**env, **env_in}
        env.setdefault("TERM", "xterm-256color")
        if kind == "pty":
            env["COLUMNS"], env["LINES"] = str(cols), str(rows)
        # `argv` is what the caller asked for; the backend's prefix (running
        # it as the account) is how it starts, and never shown back.
        proc = Proc(account, kind, run, cwd, (title or " ".join(run))[:200], cols, rows)
        try:
            proc.start([*prefix, *run], env)
        except OSError as e:
            raise ProcError("unavailable", f"The process could not be started: {e}.")
        with self._lock:
            self._table[proc.id] = proc
        return proc.describe()

    def read(self, account: str, body: Dict) -> Dict:
        proc = self._get(account, body.get("id"))
        stream = body.get("stream") or "out"
        if stream not in P.PROC_STREAMS:
            raise ProcError("bad_request", f"“stream” is one of {', '.join(P.PROC_STREAMS)}.")
        if stream == "err" and proc.kind == "pty":
            raise ProcError("bad_request", "A terminal has one stream, “out”.")
        since = body.get("since")
        if since is not None and (isinstance(since, bool) or not isinstance(since, int) or since < 0):
            raise ProcError("bad_request", "“since” is an offset, a whole number from 0.")
        wait_ms = _int_in(body.get("wait_ms"), 0, 0, P.PROC_MAX_WAIT_MS, "wait_ms")
        max_bytes = _int_in(body.get("max_bytes"), P.MAX_OUTPUT_BYTES, 1, P.MAX_OUTPUT_BYTES,
                            "max_bytes")
        return proc.read(since, stream, wait_ms, max_bytes)

    def write(self, account: str, body: Dict) -> Dict:
        proc = self._get(account, body.get("id"))
        raw = body.get("data_b64")
        if not isinstance(raw, str):
            raise ProcError("bad_request", "“data_b64” is the bytes to write, in base64.")
        try:
            data = base64.b64decode(raw, validate=True)
        except (binascii.Error, ValueError):
            raise ProcError("bad_request", "“data_b64” is not base64.")
        return {"id": proc.id, "written": proc.write(data)}

    def resize(self, account: str, body: Dict) -> Dict:
        proc = self._get(account, body.get("id"))
        cols = _int_in(body.get("cols"), proc.cols, 2, P.PROC_MAX_COLS, "cols")
        rows = _int_in(body.get("rows"), proc.rows, 2, P.PROC_MAX_ROWS, "rows")
        proc.resize(cols, rows)
        return proc.describe()

    def close(self, account: str, body: Dict) -> Dict:
        proc = self._get(account, body.get("id"))
        self._forget(proc)
        return {"id": proc.id, "closed": True}

    def list(self, account: str) -> Dict:
        return {"procs": [p.describe() for p in sorted(self._mine(account),
                                                       key=lambda p: p.started)]}

    def _forget(self, proc: Proc) -> None:
        with self._lock:
            self._table.pop(proc.id, None)
        proc.kill()

    def close_under(self, account: str, folder: Path) -> None:
        """The account's processes that were started in *folder*, ended."""
        for proc in self._mine(account):
            if proc.cwd == folder or folder in Path(proc.cwd).parents:
                self._forget(proc)

    def close_account(self, account: str) -> None:
        """Every process of one account, ended (its workstation reset)."""
        for proc in self._mine(account):
            self._forget(proc)

    def stop_all(self) -> None:
        with self._lock:
            procs = list(self._table.values())
            self._table.clear()
        for proc in procs:
            proc.kill()


__all__ = ["Proc", "ProcError", "Procs"]
