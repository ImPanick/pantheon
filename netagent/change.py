# SPDX-License-Identifier: AGPL-3.0-or-later
"""The change tier on a host: one approved command, held, guarded and run.

`B2672`, host-access phase H5. The owner, 2026-12-19: *"Apollo ... can also
alert the user "error detected" and can resolve any/all issues as need be"*.

Pantheon sends a change only after a person approved that exact command (or,
later, a playbook under Autopilot). This file is what runs it **on the
host**, and it holds three lines Pantheon cannot move:

  * **The hold.** While `/etc/pantheon/hold` exists (or the runner was started
    with `--hold`), every change is refused. The host's owner switches Pantheon
    off without touching Pantheon.
  * **The guard.** `netagent/guard.py`, the compiled list that nothing widens,
    is asked first, as the network agent's `/exec` asks it.
  * **The account.** It runs as the change account the host's setup made, which
    may run as root only the commands its sudoers drop-in lists (`sudo -n`).

**The timer** (`B2728`). A change that can cut the way in (a firewall rule, a
route, the SSH service) is sent with how to put it back, and this file arms that
here before the change runs: unless Pantheon reaches the host again and says to
keep it, the host puts it back by itself. The way network gear has long done it
("commit confirmed"), and the only one that works when the change locked
everyone out. Sent as the one command `@guarded {json}`; `@keep <id>` keeps it
and `@state <id>` says what became of it. An older copy of this file runs
neither: the shell has no command by that name, so nothing changes.

**The job** (`B2920`, `B3060`). An update, a backup or a copy can take hours, and one cut
off halfway is worse than one never started: `dpkg` stopped in the middle leaves a
machine half installed. So every approved command is a job of this machine's own:
`@long <payload>` starts it in a process that nothing else holds, with no time limit, and
answers at once, or with how it ended where that is soon. `@ended <id>` says how it stands
and what it has said so far; `@stop <id>` ends it and all it started; `@never <id>` makes
sure one that was not heard to start never will; `@done <id>...` clears what was kept of
it. One name is one job: a second start of it is refused. The hold, the guard and the
account are the same.

How a job stands is kept in one small file of a fixed size, taken before the job starts,
so a disk that fills up later can't lose how it ended.

**Lent once** (`B3040`). An account of its own, `pantheon-once`, exists here only while a
person lets one plan act as root. This file runs for it with `--once`, and then only the
commands written down in `/etc/pantheon/once`, which root alone writes, letter for letter and
until the time that stands there. The person's yes is for those, so the machine itself holds
Pantheon to them.

It is the forced command of a change certificate (`SSH_ORIGINAL_COMMAND`), the
command Tailscale SSH is sent (its argument), and what the runner calls for a
change job. Stdlib only; prints one JSON object.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import platform
import re
import signal
import stat
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence, Set, Tuple

try:
    from netagent import guard
except ImportError:  # installed on a host as /usr/local/bin/pantheon-change
    import importlib.util as _ilu
    _spec = _ilu.spec_from_file_location("pantheon_guard", "/usr/local/lib/pantheon/guard.py")
    guard = _ilu.module_from_spec(_spec)  # type: ignore[assignment]
    _spec.loader.exec_module(guard)

HOLD_PATHS = (Path("/etc/pantheon/hold"),)
TIMEOUT_SECONDS = 300
MAX_OUTPUT_CHARS = 12_000
HELD = ("This host is held by its owner (/etc/pantheon/hold exists), so it makes no change. "
        "Remove that file there to let changes through again.")


#: How long a change waits to be kept before the host puts it back.
GUARD_SECONDS = (20, 600)
GUARD_DIR = ".pantheon-guard"
GUARD_KEPT_SECONDS = 7 * 86400
_GUARD_ID = re.compile(r"^[0-9a-f]{32}\Z")


#: `B3040`. What a person lent, a file for each plan, and what takes one back.
ONCE_DIR = Path("/etc/pantheon/once")
ONCE_END = ("sudo", "-n", "/usr/local/sbin/pantheon-once-end")
#: Where the jobs of that account stand, which the change account may read: a long one is
#: asked after when the plan it was for is over, and what was lent with it.
ONCE_JOBS = Path("/var/lib/pantheon-once") / GUARD_DIR
#: Files this process holds, and what it leaves running holds after it (`_hold`).
_KEPT: List[int] = []
_MODE = [0o600]
NOT_LENT = "This is not one of the commands a person let run as root here for this plan, or its time is over. Nothing was run."
#: What may stand where a command was approved with a `{name}` in it: one plain id
#: (`src/infra_request.PLAIN`).
_FILLED = r"[A-Za-z0-9][A-Za-z0-9._:@=+-]{0,199}"


def lent(command: str, plan: str, folder: Optional[Path] = None) -> bool:
    """Whether a person let `command` run as root here for `plan`, and that is still on. What
    another plan was lent at the same time is no part of it."""
    if not _GUARD_ID.match(plan):
        return False
    try:
        ask = json.loads(((folder or ONCE_DIR) / f"{plan}.json").read_text())
        return not _is_over(plan) and time.time() < float(ask["until"]) and any(
            re.fullmatch(_FILLED.join(re.escape(str(p)) for p in parts), command) for parts in ask["commands"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


def _is_over(plan: str, *, now: bool = False) -> bool:
    """Whether Pantheon said that the plan is over (`now` says it): from then on nothing of it
    starts, whatever of it still runs."""
    folders = _job_folders()
    for folder in folders if now else ():
        try:
            (folder / f"{plan}.over").touch(mode=0o600)
            break
        except OSError:
            continue        # full: the other one is in memory
    return any((folder / f"{plan}.over").exists() for folder in folders)


def _hold(plan: str, folder: Optional[Path], *, end: bool = False, wait: bool = False) -> bool:
    """Mark that something of `plan` runs here, for as long as this process or one it leaves
    behind lives; `end` asks for the plan's end instead, which is there once nothing does."""
    import fcntl        # only on a machine that has accounts to lend root to
    fd = os.open((folder or ONCE_DIR) / f"{plan}.json", os.O_RDONLY)
    try:
        fcntl.flock(fd, (fcntl.LOCK_EX if end else fcntl.LOCK_SH) | (0 if wait else fcntl.LOCK_NB))
    except BlockingIOError:
        os.close(fd)
        return False
    _KEPT.append(fd)
    return True


def _take_back(plan: str, folder: Optional[Path]) -> Dict[str, object]:
    """`@over`. Now where nothing of the plan runs any more; else as soon as that is so: a
    command cut off in the middle of its own `sudo`, or a way back that can't be run, is
    worse than an hour more for commands a person said yes to."""
    def end() -> Dict[str, object]:
        code, out, err = finish([*ONCE_END, plan], 30, env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin"})
        return {"allowed": True, "exit_code": code, "output": _truncate(out), "stderr": _truncate(err)}
    try:
        if (folder or ONCE_DIR).joinpath(f"{plan}.json").exists():
            _is_over(plan, now=True)
        for wait in (0.0, 0.3, 0.7):       # a job that has just said how it ended is about to be gone
            time.sleep(wait)
            if _hold(plan, folder, end=True):
                return end()
        if _ends_with_us():
            return _answer(1, ENDS_WITH_US, once="runs")
        _leave_running(lambda: _hold(plan, folder, end=True, wait=True) and end(), True)
    except FileNotFoundError:
        return _answer(0, "It was taken back already.")
    except OSError as e:
        return _refused(f"What was lent could not be taken back now ({e.__class__.__name__}).")
    return _answer(0, "Something of it still runs here, and it is taken back when that ends.", once="runs")


def run_once(line: str, *, folder: Optional[Path] = None) -> Dict[str, object]:
    """`run` for the account that may be root: `@plan <id> <line>`. Each command in the line is
    held to what that plan was lent before anything starts, its way back too. What a timer or a
    job does later was held to it here."""
    said, plan, line = (str(line or "").strip().split(" ", 2) + ["", "", ""])[:3]
    if said != "@plan" or not _GUARD_ID.match(plan):
        return _refused(NOT_LENT)
    line = line.strip()
    verb, _, rest = line.partition(" ")
    if verb == "@over":
        return _take_back(plan, folder)
    if verb in ("@guarded", "@long"):
        try:
            ask = json.loads(rest) if verb == "@guarded" else _payload(rest)
            asked = [str(ask["do"]).strip()] + ([str(ask["undo"]).strip()] if verb == "@guarded" else [])
        except (ValueError, KeyError, TypeError):
            return _refused(NOT_LENT)
    elif verb in ("@keep", "@state", "@ended", "@never", "@stop", "@done"):
        asked = []
    else:
        asked = [line]
    if not all(lent(c, plan, folder) for c in asked):
        return _refused(NOT_LENT)
    _MODE[0] = 0o640        # its folder is the change account's to read, and nobody else's
    try:
        if asked and not (_hold(plan, folder) and all(lent(c, plan, folder) for c in asked)):
            return _refused(NOT_LENT)       # it is being taken back this very moment
    except OSError:
        return _refused(NOT_LENT)
    return run(line, detach=line.startswith("@"))


def held(paths: Optional[Sequence[Path]] = None) -> bool:
    return any(p.exists() for p in (HOLD_PATHS if paths is None else paths))


def _truncate(text: str) -> str:
    if len(text) <= MAX_OUTPUT_CHARS:
        return text
    return text[:MAX_OUTPUT_CHARS] + f"\n… [{len(text) - MAX_OUTPUT_CHARS} more characters]"


def _argv(command: str) -> List[str]:
    if platform.system() == "Windows":
        return ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", command]
    return ["/bin/sh", "-c", command]


def run(command: str, *, hold_paths: Optional[Sequence[Path]] = None, also_held: bool = False,
        timeout: int = TIMEOUT_SECONDS, detach: bool = False) -> Dict[str, object]:
    """Run one change. Never raises; `allowed` False carries the sentence.
    `detach`: this process ends with its answer, so a timer is a process of its
    own."""
    command = str(command or "").strip()
    if (also_held or held(hold_paths)) and not only_asks(command):
        return {"allowed": False, "error": HELD, "held": True}
    if command.startswith("@"):
        return guarded(command, lambda c, most=timeout: run(c, hold_paths=hold_paths, timeout=most), detach=detach)
    verdict = guard.check(command)
    if not verdict.allowed:
        return {"allowed": False, "error": verdict.reason, "rule": verdict.rule}
    how = prepared(command)
    try:
        code, out, err = finish(how["argv"], timeout, env=how["env"])
    except subprocess.TimeoutExpired as late:
        return {"allowed": True, "exit_code": 124, "timed_out": True, "output": _truncate(str(late.output or "")),
                "stderr": f"stopped after {timeout} seconds"}
    except OSError as e:
        return {"allowed": True, "exit_code": 127, "output": "", "stderr": f"could not start: {e}"}
    return {"allowed": True, "exit_code": code, "output": _truncate(out), "stderr": _truncate(err)}


def prepared(command: str) -> Dict[str, object]:
    """What starts `command` here: its words, its environment, its folder."""
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "HOME", "USER",
                                                         "LOGNAME", "SYSTEMROOT", "TZ")}
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    return {"argv": _argv(command), "env": env, "cwd": None}


def only_asks(command: str) -> bool:
    """What a host that is held still answers: how a job stands, and what only ends or
    clears up what Pantheon itself started there."""
    return command.startswith(("@ended ", "@never ", "@stop ", "@done "))


def finish(argv: List[str], timeout: float, *, env: Dict[str, str], cwd: Optional[str] = None) -> Tuple[int, str, str]:
    """Run `argv` to its end: `(exit code, output, errors)`. Past `timeout` it and
    all it started are ended before `TimeoutExpired` is raised, so nothing it was
    still doing lands after what comes next."""
    proc = subprocess.Popen(argv, cwd=cwd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=env,
                            stdin=subprocess.DEVNULL, errors="replace", start_new_session=True)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        raise subprocess.TimeoutExpired(argv, timeout, output=_stop(proc)) from None
    return proc.returncode, out or "", err or ""


def _stop(proc: "subprocess.Popen[str]") -> str:
    """End a command and all it started, asking first (`sudo` passes that on to
    what it runs as root, and can't pass on a kill); what it had said."""
    for ask in (signal.SIGTERM, getattr(signal, "SIGKILL", signal.SIGTERM)):
        try:
            if hasattr(os, "killpg"):
                os.killpg(proc.pid, ask)
            else:
                proc.terminate()
        except OSError:
            break       # gone already
        try:
            return proc.communicate(timeout=3)[0] or ""
        except subprocess.TimeoutExpired:
            continue
    return ""


# ── the timer ────────────────────────────────────────────────────────────────

def _guard_dir() -> Path:
    folder = Path.home() / GUARD_DIR
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    return folder


def _answer(code: int, output: str, **more: object) -> Dict[str, object]:
    return {"allowed": True, "exit_code": code, "output": output, "stderr": "", **more}


def _refused(sentence: str) -> Dict[str, object]:
    return {"allowed": False, "error": sentence}


def guarded(line: str, execute: Callable[..., Dict[str, object]], *, detach: bool,
            prepare: Callable[[str], Dict[str, object]] = prepared) -> Dict[str, object]:
    """`@guarded {"id", "do", "undo", "seconds"}`, `@keep <id>` or `@state <id>`.
    `execute` runs one command the way this host runs any (its hold, its guard,
    its account). What a timer is doing is a file's name, moved in one step, so
    a keep and a timer that meet cannot both win. `prepare` gives what starts a job
    (`@long`), or this host's refusal of it."""
    verb, _, rest = line.partition(" ")
    if verb == "@long":
        return _start_job(rest, prepare, detach=detach)
    if verb in ("@ended", "@never", "@stop", "@done"):
        return _about_job(verb, rest.split())
    if verb == "@guarded":
        try:
            ask = json.loads(rest)
            key, do, undo = str(ask["id"]), str(ask["do"]).strip(), str(ask["undo"]).strip()
            seconds = min(max(int(ask.get("seconds") or 90), GUARD_SECONDS[0]), GUARD_SECONDS[1])
        except (ValueError, KeyError, TypeError):
            return _refused("That is not a guarded change.")
        if detach and _ends_with_us():
            return _refused(ENDS_WITH_US)
        if not _GUARD_ID.match(key) or not do or not undo or do.startswith("@") or undo.startswith("@"):
            return _refused("That is not a guarded change.")
        # The way back is held to the same list first: one that could never run
        # is no way back.
        verdict = guard.check(undo)
        if not verdict.allowed:
            return {"allowed": False, "error": f"The way back would be refused here, so nothing was changed. "
                                               f"{verdict.reason}", "rule": verdict.rule}
        try:
            folder = _guard_dir()
            _tidy(folder)
            armed = folder / f"{key}.armed"
            with open(os.open(armed, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
                json.dump({"undo": undo, "until": time.time() + seconds}, f)
            _start_timer(folder, key, undo, seconds, execute, detach)
        except OSError as e:
            return _refused(f"This host could not arm the way back ({e.__class__.__name__}), so nothing was changed.")
        # It ends before the timer does, so the way back is never run first.
        result = execute(do, min(TIMEOUT_SECONDS, max(1, seconds * 2 // 3)))
        if result.get("allowed") is False:
            _claim(folder, key, "failed")       # refused: it never ran
            return result
        # One that ended badly may have cut the way in before it did, so its
        # timer stands too. Pantheon coming back in is what stops it, and a way
        # back is not run for a change that failed and cut nothing.
        return {**result, "guard": key, "seconds": seconds}
    key = rest.strip()
    if verb not in ("@keep", "@state") or not _GUARD_ID.match(key):
        return _refused("That is not a guarded change.")
    if detach and _ends_with_us():
        return _refused(ENDS_WITH_US)
    folder = _guard_dir()
    if verb == "@keep" and _claim(folder, key, "kept"):
        return _answer(0, "Kept.", guard="kept")
    state = next((p.suffix[1:] for p in folder.glob(f"{key}.*")), "unknown")
    if state == "undone":
        try:
            said = json.loads((folder / f"{key}.undone").read_text()).get("result") or {}
        except (OSError, ValueError):
            said = {}
        ok = said.get("exit_code") == 0
        return _answer(1, "The host put it back." if ok else "The host tried to put it back, and that failed.",
                       guard="undone" if ok else "undo_failed")
    return _answer(0 if state == "kept" else 1, state, guard=state)


# ── the job ──────────────────────────────────────────────────────────────────

WATCH = "--watch"
#: How a job stands, on its file: a first byte that asks it to stop, then two copies of a
#: fixed size, written in turn, so one cut off in the middle of a write leaves the other.
_HEAD, _COPY = 16, 64_000
#: How much of what it says is kept: how it began, and the latest.
SAID_FIRST, SAID_LAST = 2_000, 9_000
#: How long a start may be on its way before it is one that never happened.
START_SECONDS = 20.0
#: How long it says nothing on an open question before that is called one.
ASKS_AFTER_SECONDS = 20.0
#: How long what is stopped has to end by itself.
STOP_SECONDS = 30.0
WAIT_MOST = 25.0
_CONTROL = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07\x1b]*(?:\x07|\x1b\\)|[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_ASKS = re.compile(r"\[y(?:es)?/n(?:o)?\]|\(y(?:es)?/n(?:o)?\b[^)]*\)|\(y/i/n/o/d/z\)|\bpress\b.{0,40}\b(?:enter|return|key)\b"
                   r"|\b(?:password|passphrase|passcode|passwort)\b[^\n]{0,60}:\s*\Z", re.I)
_OPEN = re.compile(r"\?\s*\Z|\b(?:enter|type|select|choose|choice|input|continue|confirm|answer)\b[^\n]{0,80}[:>]\s*\Z", re.I)


class _Said:
    """What a job says, as it says it: the first lines and the latest, a line that is drawn
    over again kept as it is now, and no more than that however much there is."""

    def __init__(self) -> None:
        self.first: List[str] = []
        self.last: List[str] = []
        self.line, self.left_out = "", 0
        self._first = self._last = 0
        self.count, self.at = 0, time.monotonic()
        self._lock = threading.Lock()

    def add(self, data: bytes) -> None:
        text = _CONTROL.sub("", data.decode("utf-8", "replace").replace("\r\n", "\n"))
        with self._lock:
            self.count, self.at = self.count + 1, time.monotonic()
            *whole, rest = (self.line + text).split("\n")
            for line in whole:
                self._keep(self._over(line)[-SAID_LAST:])
            self.line = self._over(rest)[-SAID_LAST:]

    @staticmethod
    def _over(line: str) -> str:
        """A progress bar writes a line, goes back, and writes it again."""
        body, back = line.rstrip("\r"), line.endswith("\r")
        return body.rpartition("\r")[2] + ("\r" if back else "")

    def _keep(self, line: str) -> None:
        line = line.rstrip("\r")
        if not self.last and not self.left_out and self._first + len(line) < SAID_FIRST:
            self.first.append(line)
            self._first += len(line) + 1
            return
        self.last.append(line)
        self._last += len(line) + 1
        while self._last > SAID_LAST and len(self.last) > 1:
            gone = self.last.pop(0)
            self._last -= len(gone) + 1
            self.left_out += len(gone) + 1

    def text(self) -> str:
        with self._lock:
            more = [f"… [{self.left_out} characters left out]"] if self.left_out else []
            return "\n".join([*self.first, *more, *self.last, self.line.rstrip("\r")])

    def question(self, *, over: bool = False) -> str:
        """The question it stands at, or "": a line left open that asks something. `over`:
        it has ended, so the last thing it said is looked at whether left open or not."""
        with self._lock:
            open_ = self.line.strip()
            last = open_ or next((ln.strip() for ln in reversed(self.last or self.first) if ln.strip()), "")
        if not last or "%" in last or not (_ASKS.search(last) or (open_ or over) and _OPEN.search(last)):
            return ""
        return last[-300:]


class _Taken(Exception):
    """A job by that name is here, or was said never to be."""


class _Sheet:
    """The file that says how one job stands."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @classmethod
    def new(cls, key: str, state: Dict[str, Any]) -> "_Sheet":
        """Take its name and all the room it will ever need, now. Where the home folder is
        full, in memory: a full disk is what a job may be there to clear."""
        why: OSError = OSError("no folder")
        for folder in _job_folders():
            if cls.find(key):
                raise _Taken()
            path, made = folder / f"{key}.job", cls(folder / f"{key}.{os.urandom(4).hex()}.new")
            try:        # whole before it has its name, so nobody ever reads half of one
                with open(made.path, "xb") as f:
                    os.chmod(made.path, _MODE[0])
                    f.write(b"\0" * (_HEAD + 2 * _COPY))
                    f.flush()
                    os.fsync(f.fileno())
                if not made.write({**state, "n": 1}, sure=True):
                    raise OSError("could not write")
                os.link(made.path, path)
            except FileExistsError:
                raise _Taken() from None
            except OSError as e:
                why = e
                continue
            finally:
                made.path.unlink(missing_ok=True)
            first = cls.find(key)
            if first and first.path != path:        # given up this very moment, in the other folder
                path.unlink(missing_ok=True)
                raise _Taken()
            return cls(path)
        raise why

    @classmethod
    def find(cls, key: str) -> Optional["_Sheet"]:
        """In this account's own folders, then among those of the account that is lent root
        once, whose jobs are asked after when that is gone (`B3040`)."""
        lent_ = [ONCE_JOBS] if os.access(ONCE_JOBS, os.R_OK | os.X_OK) else []
        return next((cls(f / f"{key}.job") for f in [*_job_folders(), *lent_] if (f / f"{key}.job").exists()), None)

    def read(self) -> Optional[Dict[str, Any]]:
        """Its latest whole copy; None for a name that was given up (`@never`). One that
        can't be read is an OSError: how it stands is not known then."""
        for _ in range(3):
            raw = self.path.read_bytes()
            if len(raw) < _HEAD:
                return {"state": "cleared"} if raw else None
            both = []
            for at in (_HEAD, _HEAD + _COPY):
                size, body = raw[at:at + 8], raw[at + 72:at + _COPY]
                if size.isdigit() and hashlib.sha256(body[:int(size)]).hexdigest().encode() == raw[at + 8:at + 72]:
                    both.append(json.loads(body[:int(size)]))
            if both:
                return max(both, key=lambda s: s["n"])
            time.sleep(0.02)        # caught between two writes
        raise OSError("no whole copy")

    def write(self, state: Dict[str, Any], *, sure: bool = False) -> bool:
        """In the room it has already, over the older copy. Whether it is there."""
        body = json.dumps(state, ensure_ascii=False).encode("utf-8", "replace")
        while len(body) > _COPY - 72:
            state = {**state, "output": str(state.get("output"))[-len(str(state.get("output"))) // 2:]}
            body = json.dumps(state, ensure_ascii=False).encode("utf-8", "replace")
        whole = f"{len(body):08d}{hashlib.sha256(body).hexdigest()}".encode() + body
        try:
            with open(self.path, "r+b") as f:
                f.seek(_HEAD + (int(state["n"]) % 2) * _COPY)
                f.write(whole)
                f.flush()
                if sure:
                    os.fsync(f.fileno())
        except OSError:
            return False
        return True

    def ask_to_stop(self) -> None:
        if (self.read() or {}).get("state") in ("starting", "running"):     # a name alone stays what it is
            with open(self.path, "r+b") as f:
                f.write(b"\1")

    def asked_to_stop(self) -> bool:
        try:
            with open(self.path, "rb") as f:
                return f.read(1) == b"\1"
        except OSError:
            return False

    def clear(self) -> None:
        """Keep the name, so no late start can take it, and nothing it said."""
        os.truncate(self.path, 1)


def _job_folders() -> List[Path]:
    """Where jobs are written down: this account's own folder, then one in memory."""
    out = []
    try:
        out.append(_guard_dir())
    except OSError:
        pass        # a home that can't be written to: memory is left
    shm = Path("/dev/shm")
    if hasattr(os, "getuid") and shm.is_dir():
        mine = shm / f"pantheon-jobs-{os.getuid()}"
        try:
            mine.mkdir(mode=0o700, exist_ok=True)
            is_ = mine.lstat()
            if stat.S_ISDIR(is_.st_mode) and is_.st_uid == os.getuid() and not is_.st_mode & 0o077:
                out.append(mine)    # anyone may make a folder there, so only one that is ours alone
        except OSError:
            pass
    return out


def _payload(text: str) -> Dict[str, Any]:
    """`@long`'s own words: plain JSON, or the same in base64, which is how Pantheon sends
    it. A gate from before jobs gives the whole line to its shell, and a shell runs what
    stands in `$(...)` inside the quotes of JSON."""
    text = text.strip()
    return json.loads(text if text.startswith("{") else base64.b64decode(text, validate=True))


def _seconds(said: object) -> float:
    wait = float(said)      # type: ignore[arg-type]
    return min(wait, WAIT_MOST) if wait > 0 else 0.0        # what is no number at all is not above 0


def _start_job(rest: str, prepare: Callable[[str], Dict[str, Any]], *, detach: bool) -> Dict[str, Any]:
    try:
        ask = _payload(rest)
        key, do = str(ask["id"]), str(ask["do"]).strip()
        wait = _seconds(ask.get("wait") or 0)
    except (ValueError, KeyError, TypeError):
        return _refused("That is not a long job.")
    if not _GUARD_ID.match(key) or not do or do.startswith("@"):
        return _refused("That is not a long job.")
    verdict = guard.check(do)
    if not verdict.allowed:
        return {"allowed": False, "error": verdict.reason, "rule": verdict.rule}
    if detach and _ends_with_us():
        return _refused(ENDS_WITH_US.replace("keep a timer that puts a change back", "finish a job by itself"))
    how = prepare(do)
    if how.get("allowed") is False:
        return how
    sheet = None
    try:
        for folder in _job_folders():
            _tidy(folder)
        sheet = _Sheet.new(key, {"state": "starting", "at": time.monotonic(), "since": time.time(), "boot": _boot(), "seq": 0, "output": ""})
        _leave_watcher(json.dumps({"path": str(sheet.path), **how}).encode())
    except _Taken:
        return _refused("That job was started here already.")
    except OSError as e:
        if sheet:
            sheet.path.unlink(missing_ok=True)
        return _refused(f"This host could not start it as a job of its own ({e.__class__.__name__}: {e.strerror or e}), so nothing was run.")
    return _how_it_stands(sheet, wait, None)


def _leave_watcher(spec: bytes) -> None:
    """A second process of this file, which outlives this one, the connection and a restart
    of whatever runs this. What it is to run goes in by its input, and is on no disk."""
    here = Path(__file__).resolve()
    env, words = dict(os.environ), [str(here)]
    if __name__.startswith("netagent") or __package__ == "netagent":
        words = ["-m", "netagent.change"]
        env["PYTHONPATH"] = str(here.parent.parent)
    more: Dict[str, Any] = {"start_new_session": True}
    if os.name == "nt":
        more = {"creationflags": getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    proc = subprocess.Popen([sys.executable, *words, WATCH], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL, env=env, cwd=os.path.abspath(os.sep), pass_fds=tuple(_KEPT), **more)     # what is lent stays while it does
    try:
        proc.stdin.write(spec)
        proc.stdin.close()
    except OSError:
        pass        # it ended before it read: the sheet says that nothing was started
    threading.Thread(target=proc.wait, daemon=True).start()     # where this process stays, so none is left a zombie


def _watch(spec: bytes) -> int:
    """The process that stays with one job: runs it, keeps what it says, writes down how it
    stands, ends it when asked to, and has no time limit of its own. What ends everything
    on the machine asks it to end too; it stays to write down how the job ended."""
    ask = json.loads(spec)
    sheet = _Sheet(Path(ask["path"]))
    try:
        state = sheet.read()
    except OSError:
        return 1
    if not state or state["state"] != "starting" or time.monotonic() - float(state["at"]) > START_SECONDS:
        return 1        # said to have never started by now, so it must not
    said, me = _Said(), os.getpid()
    state.update(state="running", pid=me, born=_born(me))

    def note(sure: bool = False, **more: object) -> bool:
        state.update(more)
        state["n"] = int(state["n"]) + 1
        return sheet.write(state, sure=sure)
    if not note(sure=True):
        return 1
    try:
        more = {} if os.name == "nt" else {"start_new_session": True}
        proc = subprocess.Popen(ask["argv"], cwd=ask.get("cwd"), env=ask["env"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, **more)
    except (OSError, ValueError) as e:
        return _write_end(note, exit_code=127, output=f"could not start: {e}")
    note(job_pid=proc.pid, job_born=_born(proc.pid))

    def listen() -> None:
        while True:
            data = os.read(proc.stdout.fileno(), 65536)
            if not data:
                return
            said.add(data)
    ears = threading.Thread(target=listen, daemon=True)
    ears.start()
    ending: Optional[_Ending] = None
    seen, wrote, looked, worked, pause = 0, time.monotonic(), 0.0, None, 0.02
    while True:
        gone = proc.poll() is not None
        if gone and (ending.over() if ending else proc.returncode >= 0 or _born(proc.pid) or not _tree([proc.pid], itself=False)):
            break           # one ended from outside is not over while what it was doing goes on
        now = time.monotonic()
        if ending is None and sheet.asked_to_stop():
            ending = _Ending(proc, str(state.get("job_born") or ""))
            note(stopping=True, seq=int(state["seq"]) + 1)
        elif ending is not None and ending.go_on() and not state.get("cant_stop"):
            note(cant_stop=True, seq=int(state["seq"]) + 1)
        asks = state.get("asks") or ""
        if now - looked >= 5.0:
            looked = now
            used = _work(proc.pid)
            asks = said.question() if now - said.at >= ASKS_AFTER_SECONDS and used == worked else ""
            worked = used
        if said.count != seen and now - wrote >= 1.0 or asks != (state.get("asks") or "") or now - wrote >= 60:
            seen, wrote = said.count, now
            note(output=said.text(), quiet_since=said.at, asks=asks, seq=int(state["seq"]) + 1)
        time.sleep(pause)
        pause = min(pause * 1.3, 0.5)
    ears.join(3.0)          # what it left running keeps its output open, and is not waited for
    code = proc.returncode
    return _write_end(note, ran_for=int(time.monotonic() - float(state["at"])), output=said.text(), exit_code=code if code >= 0 else 128 - code, signal=-code if code < 0 else 0,
                      asks=said.question(over=True) if code else "", stopped=ending is not None)


def _write_end(note: Callable[..., bool], **end: object) -> int:
    """How it ended, on the disk for sure. Tried until it is: it is the one thing nobody
    else can say."""
    until, pause = time.monotonic() + 7 * 86400, 0.2
    while not note(sure=True, state="ended", **end) and time.monotonic() < until:
        time.sleep(pause)
        pause = min(pause * 2, 60.0)
    return 0


class _Ending:
    """Stopping a job: it and all it started are asked to end, and what has not after
    `STOP_SECONDS` is ended. `sudo` passes the asking on; the rest of what runs as root is
    ended through `sudo` where this account may do that."""

    def __init__(self, proc: "subprocess.Popen[bytes]", born: str = "") -> None:
        self.proc, self.since, self.forced = proc, time.monotonic(), 0.0
        self.known: Dict[int, str] = {proc.pid: born}
        self._look()
        self._send(signal.SIGTERM)

    def _look(self) -> None:
        for pid in _tree([p for p, born in self.known.items() if _born(p) in ("", born)]):      # not a number given again
            self.known.setdefault(pid, _born(pid))

    def _left(self) -> List[int]:
        return [p for p, born in self.known.items() if p != self.proc.pid and _alive(p, born)]

    def over(self) -> bool:
        self._look()
        return not self._left()

    def _send(self, sig: int) -> None:
        if os.name == "nt":
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.proc.pid)], capture_output=True, timeout=30, stdin=subprocess.DEVNULL)
            return
        no = []
        for pid in ([self.proc.pid] if self.proc.poll() is None else []) + self._left():
            try:
                os.kill(pid, sig)
            except ProcessLookupError:
                continue
            except PermissionError:
                no.append(str(pid))
        if no:
            try:
                subprocess.run(["sudo", "-n", "kill", f"-{int(sig)}", *no], capture_output=True, timeout=10, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                pass        # it may not: `go_on` says what is left

    def go_on(self) -> bool:
        """Once more round. Whether something is left that this account can't end."""
        self._look()
        now = time.monotonic()
        if now - self.since < STOP_SECONDS:
            return False
        if now - self.forced >= 5.0 and self.forced <= self.since + STOP_SECONDS + 30:
            self.forced = now
            self._send(getattr(signal, "SIGKILL", signal.SIGTERM))
            return False
        return now - self.since > STOP_SECONDS + 15


def _processes() -> Iterator[Tuple[int, int, int, int]]:
    """Every process: its number, its parent's, the first of its session (or of its group,
    where a machine tells no more), and the time it has worked."""
    if Path("/proc/self/stat").exists():
        for one in Path("/proc").iterdir():
            if one.name.isdigit():
                try:
                    has = (one / "stat").read_text(errors="replace").rpartition(")")[2].split()
                    if has[0] != "Z":
                        yield int(one.name), int(has[1]), int(has[3]), int(has[11]) + int(has[12])
                except (OSError, IndexError, ValueError):
                    continue        # ended while it was looked at
        return
    if os.name == "nt":
        return
    try:
        said = subprocess.run(["ps", "-axo", "pid=,ppid=,pgid="], capture_output=True, text=True, timeout=10, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return
    for line in said.splitlines():
        has = line.split()
        if len(has) == 3 and all(t.isdigit() for t in has):
            yield int(has[0]), int(has[1]), int(has[2]), 0


def _tree(roots: Sequence[int], *, itself: bool = True) -> Set[int]:
    """`roots` and all they started: what hangs on them, and what was let go in the
    background and is still in the session one of them began."""
    under: Dict[int, List[int]] = {}
    for pid, parent, first, _ in _processes():
        under.setdefault(parent, []).append(pid)
        if first not in (0, pid, parent):
            under.setdefault(first, []).append(pid)
    out, todo = set(), list(roots)
    while todo:
        pid = todo.pop()
        if pid not in out:
            out.add(pid)
            todo += under.get(pid, [])
    return out if itself else out - set(roots)


def _work(root: int) -> int:
    """The time a job and all it started have worked: one that waits for an answer works none."""
    mine = _tree([root])
    return sum(work for pid, _, _, work in _processes() if pid in mine)


def _about_job(verb: str, words: List[str]) -> Dict[str, Any]:
    if not words or not all(_GUARD_ID.match(w) for w in (words if verb == "@done" else words[:1])):
        return _refused("That is not a long job.")
    if verb == "@done":
        for key in words:
            sheet = _Sheet.find(key)
            try:
                if sheet and (sheet.read() or {}).get("state") == "ended":
                    sheet.clear()
            except OSError:
                continue        # it goes with its week
        return _answer(0, "Cleared.", long="cleared", v=2)
    key = words[0]
    sheet = _Sheet.find(key)
    if sheet is None:
        if verb not in ("@never", "@stop"):      # a stop that comes before the start keeps it from starting
            return _answer(1, "No job by that name was started here.", long="unknown", v=2, boot=_boot())
        for folder in _job_folders():
            given_up = folder / f"{key}.job"
            try:
                os.close(os.open(given_up, os.O_WRONLY | os.O_CREAT | os.O_EXCL, _MODE[0]))
                other = next((f / given_up.name for f in _job_folders() if f != folder and (f / given_up.name).exists()), None)
                if other:       # it started this very moment, in the other folder
                    given_up.unlink(missing_ok=True)
                    break
                return _answer(1, "It never started here, and won't.", long="never", v=2)
            except FileExistsError:
                break       # it started this very moment
            except OSError:
                continue
        sheet = _Sheet.find(key)
        if sheet is None:
            return _answer(1, "No job by that name was started here.", long="unknown", v=2, boot=_boot())
    if verb == "@stop":
        try:
            sheet.ask_to_stop()
        except OSError as e:
            return _answer(1, f"The stop could not be passed on here ({e}).", v=2)
    try:
        wait = _seconds(words[1]) if len(words) > 1 else 0.0
        seen = int(words[2]) if len(words) > 2 else None
    except ValueError:
        return _refused("That is not a long job.")
    return _how_it_stands(sheet, wait, seen)


def _how_it_stands(sheet: _Sheet, wait: float, seen: Optional[int]) -> Dict[str, Any]:
    """How a job stands: now, or once there is more to say than `seen`, `wait` at most."""
    until, pause = time.monotonic() + wait, 0.03
    while True:
        try:
            state = sheet.read()
        except OSError as e:
            return _answer(1, f"How it stands can't be read here now ({e}).", v=2)      # asked again: nothing is said of it
        got = _stands(state)
        if (got["long"] != "running" or seen is not None and state and int(state["seq"]) > seen
                or time.monotonic() >= until):
            return got
        time.sleep(pause)
        pause = min(pause * 1.5, 0.3)


def _stands(state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if state is None:
        return _answer(1, "It never started here, and won't.", long="never", v=2)
    if state["state"] == "cleared":
        return _answer(1, "It ended here, and what was kept of it was cleared.", long="cleared", v=2)
    more: Dict[str, Any] = {"v": 2, "output": state.get("output") or "", "asks": state.get("asks") or "",
                               "ran_for": state.get("ran_for") or max(0, int(time.monotonic() - float(state["at"])))}
    if state["state"] == "ended":
        return {"allowed": True, "stderr": "", "exit_code": state.get("exit_code"), **more, "long": "ended",
                "signal": state.get("signal") or 0, "stopped": bool(state.get("stopped"))}
    restarted = state.get("boot") != _boot() or time.monotonic() < float(state["at"])
    if state["state"] == "starting" and not restarted:
        if time.monotonic() - float(state["at"]) > START_SECONDS + 5:
            return _answer(1, "It could not be started here.", long="never", v=2)
    elif restarted or not _alive(int(state["pid"]), state.get("born")):
        if not restarted and state.get("job_pid") and _alive(int(state["job_pid"]), state.get("job_born")):
            return {**_answer(0, ""), **more, "long": "running", "seq": state["seq"], "unwatched": True}
        return {**_answer(1, ""), **more, "ran_for": 0, "long": "lost", "restarted": restarted}
    quiet = time.monotonic() - float(state.get("quiet_since") or state["at"])
    return {**_answer(0, ""), **more, "long": "running", "seq": state["seq"], "quiet": max(0, int(quiet)),
            "stopping": bool(state.get("stopping")), "cant_stop": bool(state.get("cant_stop"))}


def _read(folder: Path, name: str) -> Dict[str, object]:
    """A job's file as the folder itself lists it, so what was sent only ever picks one that is there."""
    for f in folder.iterdir():
        if f.name == name:
            return json.loads(f.read_text())
    raise FileNotFoundError(name)


def _boot() -> str:
    """Which start of the machine this is, where it says."""
    try:
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    except OSError:
        return ""


def _born(pid: int) -> str:
    """When a process began, where the machine says: a number alone is given again."""
    if os.name == "nt":
        return _windows_process(pid)[1]
    try:
        return Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        pass        # gone, or a machine without /proc
    if Path("/proc/self/stat").exists():
        return ""
    try:
        return subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True, timeout=10,
                              stdin=subprocess.DEVNULL).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _alive(pid: int, born: object = "") -> bool:
    if os.name == "nt":         # a signal of 0 is Ctrl+C there
        there, when = _windows_process(pid)
        return there and (not born or when == born)
    try:
        state = Path(f"/proc/{pid}/stat").read_text(errors="replace").rpartition(")")[2].split()
        return state[0] != "Z" and (not born or state[19] == born)
    except (OSError, IndexError):
        pass        # gone, or a machine without /proc: asked the plain way
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        pass            # there, and another account's
    return not born or _born(pid) == born


def _windows_process(pid: int) -> Tuple[bool, str]:
    """Whether a process is there, and when it began, as Windows says it."""
    import ctypes       # Windows alone, and there from the start
    from ctypes import wintypes
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel.GetProcessTimes.argtypes = [wintypes.HANDLE] + [ctypes.POINTER(wintypes.FILETIME)] * 4
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    handle = kernel.OpenProcess(0x1000, False, pid)     # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return False, ""
    try:
        code, times = wintypes.DWORD(), [wintypes.FILETIME() for _ in range(4)]
        kernel.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel.GetProcessTimes(handle, *(ctypes.byref(t) for t in times))
        return code.value == 259, f"{times[0].dwHighDateTime}-{times[0].dwLowDateTime}"      # STILL_ACTIVE
    finally:
        kernel.CloseHandle(handle)


ENDS_WITH_US = ("This host ends everything an account started when it signs out (KillUserProcesses in logind.conf), so it "
                "can't keep a timer that puts a change back. Its owner adds this account to KillExcludeUsers there.")


def _ends_with_us() -> bool:
    """Whether systemd-logind would end a timer along with the sign-in that left it."""
    try:
        said = subprocess.run(["loginctl", "show-session", "--property=KillUserProcesses", "--property=KillExcludeUsers"],
                              capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.TimeoutExpired):
        return False        # no logind here, so nothing ends it
    has = dict(line.split("=", 1) for line in said.splitlines() if "=" in line)
    import pwd      # only where a process is left behind, which is never Windows
    me = pwd.getpwuid(os.getuid()).pw_name
    return has.get("KillUserProcesses") == "yes" and me not in has.get("KillExcludeUsers", "").split()


def _claim(folder: Path, key: str, state: str) -> bool:
    try:
        os.rename(folder / f"{key}.armed", folder / f"{key}.{state}")
        return True
    except OSError:
        return False


def _tidy(folder: Path) -> None:
    for old in folder.glob("*.*"):
        try:
            if time.time() - old.stat().st_mtime > GUARD_KEPT_SECONDS:
                old.unlink()
        except OSError:
            continue        # gone already, or not ours: the next change looks again


def _put_back(folder: Path, key: str, undo: str, seconds: int, execute: Callable[[str], Dict[str, object]]) -> None:
    until = time.monotonic() + seconds
    while (left := until - time.monotonic()) > 0:       # kept, and it has nothing to wait for
        time.sleep(min(left, 1.0))
        if not (folder / f"{key}.armed").exists():
            return
    if not _claim(folder, key, "undoing"):
        return
    result = execute(undo)
    done = folder / f"{key}.undoing"
    done.write_text(json.dumps({"result": {k: result.get(k) for k in ("allowed", "exit_code", "output", "stderr", "error")}}))
    os.rename(done, folder / f"{key}.undone")


def resume(execute: Optional[Callable[[str], Dict[str, object]]] = None) -> int:
    """Take up the timers a runner or an agent that stopped left behind, so a
    restart in the middle still puts the change back; how many."""
    n = 0
    for armed in _guard_dir().glob("*.armed"):
        try:
            ask = json.loads(armed.read_text())
            left = max(0, int(float(ask["until"]) - time.time()))
            undo = str(ask["undo"])
        except (OSError, ValueError, KeyError, TypeError):
            continue        # half written: its change never ran
        _start_timer(armed.parent, armed.stem, undo, left, execute or run, False)
        n += 1
    return n


def _start_timer(folder: Path, key: str, undo: str, seconds: int, execute: Callable[[str], Dict[str, object]],
                 detach: bool) -> None:
    """Wait, then put it back, whatever happens to the connection that asked:
    a process of its own where this one ends with its answer (SSH), else a
    thread of the one that stays (the runner, the network agent)."""
    _leave_running(lambda: _put_back(folder, key, undo, seconds, execute), detach)


def _leave_running(work: Callable[[], None], detach: bool) -> None:
    if not detach:
        threading.Thread(target=work, daemon=True).start()
        return
    if not hasattr(os, "fork"):
        raise OSError("no way to leave a process behind")
    child = os.fork()
    if child:
        os.waitpid(child, 0)
        return
    os.setsid()             # the session SSH opened ends without it
    if os.fork():
        os._exit(0)
    try:
        nothing = os.open(os.devnull, os.O_RDWR)
        for fd in (0, 1, 2):
            os.dup2(nothing, fd)
        for fd in range(3, 256):
            if fd not in _KEPT:
                try:
                    os.close(fd)
                except OSError:
                    pass        # it wasn't open
        work()
    finally:
        os._exit(0)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == [WATCH]:         # this file's own second process: never a command that was sent
        for name in ("SIGTERM", "SIGHUP", "SIGINT"):
            if hasattr(signal, name):
                signal.signal(getattr(signal, name), lambda *_: None)       # not SIG_IGN, which the job would inherit
        return _watch(sys.stdin.buffer.read())
    if args == ["--once"]:
        result = run_once(os.environ.get("SSH_ORIGINAL_COMMAND", ""))
        print(json.dumps(result))
        return 0 if result.get("allowed") and result.get("exit_code") == 0 else 1
    command = " ".join(args) if args else os.environ.get("SSH_ORIGINAL_COMMAND", "")
    # A timer has to outlive this process, which ends with its answer.
    result = run(command, detach=True) if command.startswith("@") else run(command)
    print(json.dumps(result))
    return 0 if result.get("allowed") and result.get("exit_code") == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
