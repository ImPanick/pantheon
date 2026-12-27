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

**The long job** (`B2920`). An update, a backup or a copy can take an hour, and one
cut off halfway is worse than one never started: `dpkg` stopped in the middle leaves a
machine half installed. `@long {json}` runs one command to its end in a process of its
own, whatever becomes of the connection that asked, and `@ended <id>` says how it is
going or how it ended. The hold, the guard and the account are the same.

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

import json
import os
import platform
import re
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence, Tuple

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
#: How long a long job may run, in minutes, and how much of its end is kept.
LONG_MINUTES = (1, 240)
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
        return time.time() < float(ask["until"]) and any(
            re.fullmatch(_FILLED.join(re.escape(str(p)) for p in parts), command) for parts in ask["commands"])
    except (OSError, ValueError, KeyError, TypeError):
        return False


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
    long job does later was held to it here."""
    said, plan, line = (str(line or "").strip().split(" ", 2) + ["", "", ""])[:3]
    if said != "@plan" or not _GUARD_ID.match(plan):
        return _refused(NOT_LENT)
    line = line.strip()
    verb, _, rest = line.partition(" ")
    if verb == "@over":
        return _take_back(plan, folder)
    if verb in ("@guarded", "@long"):
        try:
            ask = json.loads(rest)
            asked = [str(ask["do"]).strip()] + ([str(ask["undo"]).strip()] if verb == "@guarded" else [])
        except (ValueError, KeyError, TypeError):
            return _refused(NOT_LENT)
    elif verb in ("@keep", "@state", "@ended"):
        asked = []
    else:
        asked = [line]
    if not all(lent(c, plan, folder) for c in asked):
        return _refused(NOT_LENT)
    _MODE[0] = 0o640        # its folder is the change account's to read, and nobody else's
    try:
        if asked and not _hold(plan, folder):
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
    env = {k: v for k, v in os.environ.items() if k in ("PATH", "LANG", "LC_ALL", "HOME", "USER",
                                                         "LOGNAME", "SYSTEMROOT", "TZ")}
    env.setdefault("PATH", "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin")
    try:
        code, out, err = finish(_argv(command), timeout, env=env)
    except subprocess.TimeoutExpired as late:
        return {"allowed": True, "exit_code": 124, "timed_out": True, "output": _truncate(str(late.output or "")),
                "stderr": f"stopped after {timeout} seconds"}
    except OSError as e:
        return {"allowed": True, "exit_code": 127, "output": "", "stderr": f"could not start: {e}"}
    return {"allowed": True, "exit_code": code, "output": _truncate(out), "stderr": _truncate(err)}


def only_asks(command: str) -> bool:
    """`@ended <id>` says how a job stands and changes nothing, so a host that is held answers it."""
    return command.startswith("@ended ")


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


def guarded(line: str, execute: Callable[..., Dict[str, object]], *, detach: bool) -> Dict[str, object]:
    """`@guarded {"id", "do", "undo", "seconds"}`, `@keep <id>` or `@state <id>`.
    `execute` runs one command the way this host runs any (its hold, its guard,
    its account). What a timer is doing is a file's name, moved in one step, so
    a keep and a timer that meet cannot both win."""
    verb, _, rest = line.partition(" ")
    if verb in ("@long", "@ended"):
        return _long(verb, rest, execute, detach=detach)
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


# ── the long job ─────────────────────────────────────────────────────────────

def _long(verb: str, rest: str, execute: Callable[..., Dict[str, object]], *, detach: bool) -> Dict[str, object]:
    """`@long {"id", "do", "minutes"}` starts it and answers at once; `@ended <id>`
    answers how it stands. `running` and `ended` are a file's name, as a timer's is."""
    if verb == "@long":
        try:
            ask = json.loads(rest)
            key, do = str(ask["id"]), str(ask["do"]).strip()
            minutes = min(max(int(ask.get("minutes") or 60), LONG_MINUTES[0]), LONG_MINUTES[1])
        except (ValueError, KeyError, TypeError):
            return _refused("That is not a long job.")
        if not _GUARD_ID.match(key) or not do or do.startswith("@"):
            return _refused("That is not a long job.")
        verdict = guard.check(do)       # said now, and asked again where it runs
        if not verdict.allowed:
            return {"allowed": False, "error": verdict.reason, "rule": verdict.rule}
        if detach and _ends_with_us():
            return _refused(ENDS_WITH_US.replace("keep a timer that puts a change back", "finish a long job"))
        try:
            folder = _guard_dir()
            _tidy(folder)
            if any(folder.glob(f"{key}.*")):
                return _refused("That job was started here already.")
            with open(os.open(folder / f"{key}.running", os.O_WRONLY | os.O_CREAT | os.O_EXCL, _MODE[0]), "w") as f:
                json.dump({"since": time.time(), "until": time.time() + minutes * 60, "boot": _boot()}, f)
            _leave_running(lambda: _to_its_end(folder, key, do, minutes * 60, execute), detach)
        except OSError as e:
            return _refused(f"This host could not start it as a job of its own ({e.__class__.__name__}), so nothing was run.")
        return _answer(0, "Started.", long="running")
    key = rest.strip()
    if not _GUARD_ID.match(key):
        return _refused("That is not a long job.")
    folder = _guard_dir()
    if not any(f.name.startswith(f"{key}.") for f in folder.iterdir()) and os.access(ONCE_JOBS, os.R_OK | os.X_OK):
        folder = ONCE_JOBS
    try:
        return {**_read(folder, f"{key}.ended"), "long": "ended"}
    except (OSError, ValueError):
        pass        # not ended, or never here: the next question says which
    try:
        ask = _read(folder, f"{key}.running")
    except (OSError, ValueError):
        return _answer(1, "No job by that name was started here.", long="unknown")
    if time.time() > float(ask["until"]) + 60 or ask.get("boot") != _boot() or ask.get("pid") and not _alive(int(ask["pid"]), ask.get("born")):
        try:        # it may have ended between the two looks
            return {**_read(folder, f"{key}.ended"), "long": "ended"}
        except (OSError, ValueError):
            pass    # it left no ending: said below
        return _answer(1, "It was cut off, by a restart or by hand, and how far it got is not known.", long="lost")
    return _answer(0, f"Running for {int(time.time() - float(ask['since']))} seconds.", long="running")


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
    """When a process began, where the machine says: a number alone is given again after a restart."""
    try:
        return Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[19]
    except (OSError, IndexError):
        return ""


def _alive(pid: int, born: object = "") -> bool:
    if os.name == "nt":         # no question there: a signal of 0 is Ctrl+C. The job is a thread of this very process
        return pid == os.getpid()
    if born and _born(pid) != born:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except OSError:
        return True         # there, and another account's
    return True


def _to_its_end(folder: Path, key: str, do: str, seconds: int, execute: Callable[..., Dict[str, object]]) -> None:
    going = folder / f"{key}.running"
    begun = folder / f"{key}.begun"
    begun.write_text(json.dumps({**json.loads(going.read_text()), "pid": os.getpid(), "born": _born(os.getpid())}))
    os.chmod(begun, _MODE[0])
    os.rename(begun, going)
    result = execute(do, seconds)
    done = folder / f"{key}.ending"
    done.write_text(json.dumps(result))
    os.chmod(done, _MODE[0])
    os.rename(done, folder / f"{key}.ended")
    going.unlink(missing_ok=True)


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
