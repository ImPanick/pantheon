# SPDX-License-Identifier: AGPL-3.0-or-later
"""Background job execution for the agent's `bash` tool.

Long commands (installs, ffmpeg, model downloads) should NOT block the chat
stream — a multi-minute held SSE connection is fragile (model-stops-early,
timeouts, tab suspend). Instead we launch them **detached** and let an
always-on monitor re-invoke the agent when they finish ("auto-continue").

Design goals:
  * Restart-safe: status is derived from an on-disk exit-code file, not a live
    PID, so a uvicorn restart never loses a job or its result.
  * Idempotent follow-up: a job stays {done, followed_up: False} until the
    agent has actually been re-invoked, so completion can never silently
    "do nothing" — the monitor retries on the next tick.
  * Bounded: a hard max-runtime marks a runaway job failed and STILL triggers
    a follow-up ("timed out"), so you always hear back.

This module only owns launch + state. The monitor / agent re-invocation lives
in the caller (so this stays import-light and unit-testable).

`B2323`: with the workstation on, a job runs in the person's workstation
instead, as one of its processes (`workstation/code_procs.py`, a "pipe"), so
the Code window's terminal panel shows it as a read-only tab while it runs.
Its record says `where: "workstation"`; `sync_workstation()`, which the
monitor awaits each tick, copies its output into the same log file and writes
the same exit file, so everything below reads it as it reads a local job.

With more than one copy of Pantheon the store is one file they share, and a
job is a process of the copy that started it, so its record names that copy
(`copy`): only that copy reads whether it still runs and continues the chat
when it ends. A copy that has stopped leaves its jobs to the one holding the
duties lease (`_ours`). A change to the file is made under a lock across
copies (`_changing`).
"""

from __future__ import annotations

import base64
import contextlib
import json
import logging
import os
import re
import shlex
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.atomic_io import atomic_write_json
from core.platform_compat import (
    IS_WINDOWS,
    detached_popen_kwargs,
    find_bash,
    git_bash_path,
    kill_process_tree,
    pid_alive,
    process_start_token,
)

from src.constants import BG_JOBS_DIR, BG_JOBS_FILE

logger = logging.getLogger(__name__)

_JOBS_DIR = Path(BG_JOBS_DIR)
_STORE = Path(BG_JOBS_FILE)

# A job that runs longer than this is presumed stuck and reaped (the agent
# still gets a "timed out" follow-up so nothing hangs forever).
DEFAULT_MAX_RUNTIME_S = 3600  # 1 hour
# Cap how much captured output we keep / feed back to the model.
_MAX_OUTPUT_CHARS = 16000
# How long a finished-and-followed-up job (record + its .sh/.cmd.sh/.log/.exit
# files) is kept before pruning, so neither the store nor data/bg_jobs/ grows
# without bound. The agent has already consumed the result by then.
_RETENTION_S = 3600  # 1 hour after follow-up


def _load() -> Dict[str, Dict[str, Any]]:
    try:
        if _STORE.exists():
            data = json.loads(_STORE.read_text(encoding="utf-8")) or {}
            if not isinstance(data, dict):
                return {}
            return {str(job_id): rec for job_id, rec in data.items() if isinstance(rec, dict)}
    except Exception:
        pass
    return {}


def _save(jobs: Dict[str, Dict[str, Any]]) -> None:
    atomic_write_json(str(_STORE), jobs, indent=2)


@contextlib.contextmanager
def _changing():
    """Held from reading the store to writing it, so another copy's change in
    between is not written over. Nothing on SQLite, where there is one copy."""
    from src import leader
    if leader.alone():
        yield
        return
    from core.auth import _FileLock
    _STORE.parent.mkdir(parents=True, exist_ok=True)
    with _FileLock(str(_STORE) + ".lock"):
        yield


def _this_copy() -> Dict[str, str]:
    from src import leader
    return {} if leader.alone() else {"copy": leader.REPLICA_ID}


def _ours(rec: Dict[str, Any]) -> bool:
    """Whether this copy looks after ``rec``: it started it, or the copy that
    did (or an older Pantheon, which named none) is gone and this one leads."""
    from src import leader
    if leader.alone() or rec.get("copy") == leader.REPLICA_ID:
        return True
    return leader.is_leader() and leader.copy_is_gone(rec.get("copy"))


def _left_by_a_stopped_copy(rec: Dict[str, Any]) -> bool:
    from src import leader
    return not leader.alone() and rec.get("copy") != leader.REPLICA_ID


def _pid_alive(pid: Optional[int]) -> bool:
    # Delegates to the platform-safe probe. NB: a bare os.kill(pid, 0) is unsafe
    # on Windows — CPython routes it to TerminateProcess, which would KILL the
    # job we're only trying to check. core.platform_compat.pid_alive handles
    # both OSes correctly.
    return pid_alive(pid)


# `B1927`. What a stored pid is now, asked before any signal. The store keeps
# a job's pid across restarts, and after a reboot or a container restart (pids
# count from 1 again) that number can be another program, or one of Pantheon's
# own threads or children.
OWNED, GONE, FOREIGN, UNVERIFIABLE = "owned", "gone", "foreign", "unverifiable"
_NOT_SIGNALLED_WHY = {
    GONE: "its process had already ended",
    FOREIGN: "its process id now belongs to another program",
    UNVERIFIABLE: "Pantheon cannot confirm its process is still this job, so it may still be running",
}


def _command_line(pid: int) -> Optional[str]:
    """The command line ``pid`` runs, its arguments joined by spaces: "" when
    no process has that pid, None when it cannot be read."""
    if Path("/proc/self/cmdline").exists():
        try:
            raw = Path(f"/proc/{pid}/cmdline").read_bytes()
        except FileNotFoundError:
            return ""
        except OSError:
            return None
        return raw.replace(b"\0", b" ").decode("utf-8", "replace").strip()
    try:   # macOS and the BSDs: no /proc
        done = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)],
                              capture_output=True, text=True, timeout=2)
    except Exception:
        return None
    line = (done.stdout or "").strip()
    if not line and done.returncode != 0:
        return ""
    return line


def _owned(rec: Dict[str, Any]) -> str:
    """`B1927`. Whether ``rec``'s pid is still its job: OWNED, GONE (no such
    process), FOREIGN (another program holds the pid) or UNVERIFIABLE.

    On POSIX `launch` starts the job's wrapper as ``bash <jobs dir>/<id>.sh``,
    so its command line names the job. Windows has no command line to trust
    and hands pids out again quickly, so `launch` keeps when the process
    started (`process_start_token`); a record from before that proves nothing.
    """
    pid, job_id = rec.get("pid"), str(rec.get("id") or "")
    if type(pid) is not int or pid <= 0 or not job_id:
        return UNVERIFIABLE
    if IS_WINDOWS:
        started = process_start_token(pid)
        if started is None:
            return UNVERIFIABLE if _pid_alive(pid) else GONE
        if not rec.get("start_token"):
            return UNVERIFIABLE
        return OWNED if started == rec["start_token"] else FOREIGN
    line = _command_line(pid)
    if line is None:
        return UNVERIFIABLE
    if not line:
        return GONE
    names_the_job = re.search(r"(?:^|[\s/\\])" + re.escape(job_id) + r"\.(?:sh|cmd)(?:\s|$)", line)
    return OWNED if names_the_job else FOREIGN


def not_signalled_reason(rec: Dict[str, Any]) -> str:
    """`B1927`. Why a job's pid was not signalled, in words; "" when it was."""
    return _NOT_SIGNALLED_WHY.get(rec.get("not_signalled") or "", "")


def launch(command: str, session_id: str, cwd: Optional[str] = None,
           max_runtime_s: int = DEFAULT_MAX_RUNTIME_S,
           env: Optional[Dict[str, str]] = None) -> Dict[str, Any]:
    """Launch `command` detached. Returns the job record (status='running').

    Output + the final exit code are written to files so status survives a
    server restart. The process is put in its own session (setsid) so it
    outlives the request/stream that started it. `env` is the job's whole
    environment (`B1640`: the dispatcher passes Pantheon's with the person's
    `$PANTHEON_PROJECTS`); without it the job inherits Pantheon's, as before.
    """
    _JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:12]
    log_path = _JOBS_DIR / f"{job_id}.log"
    exit_path = _JOBS_DIR / f"{job_id}.exit"

    # The user command goes in its OWN script file, run as a child `bash`. This
    # is what isolates it: an `exit` inside it only ends that child (so the
    # wrapper still records the exit code), and — unlike textually wrapping the
    # command in `( … )` — the wrapper can't be broken by an unbalanced paren or
    # a trailing line-continuation in the command. `$?` is the child's real
    # exit status.
    bash = find_bash()
    if bash:
        # POSIX, or Windows with Git Bash/WSL. The user command goes in its OWN
        # script file, run as a child `bash` — an `exit` inside it only ends
        # that child (so the wrapper still records the exit code), and an
        # unbalanced paren / trailing line-continuation in the command can't
        # break the wrapper. `$?` is the child's real exit status. Paths are
        # emitted as POSIX (forward-slash) + shell-quoted so Git Bash on Windows
        # handles drive paths and spaces correctly.
        cmd_path = _JOBS_DIR / f"{job_id}.cmd.sh"
        cmd_path.write_text(command + "\n", encoding="utf-8")
        lp, xp, cp = (shlex.quote(git_bash_path(p)) for p in (log_path, exit_path, cmd_path))
        script_path = _JOBS_DIR / f"{job_id}.sh"
        script_path.write_text(
            f"bash {cp} > {lp} 2>&1\n"
            f"echo $? > {xp}\n",
            encoding="utf-8",
        )
        argv = [bash, str(script_path)]
    else:
        # Windows without any bash installed: cmd.exe wrapper. The command runs
        # in its own child .cmd so %ERRORLEVEL% is the command's real exit code.
        child_path = _JOBS_DIR / f"{job_id}.child.cmd"
        child_path.write_text("@echo off\r\n" + command + "\r\n", encoding="utf-8")
        script_path = _JOBS_DIR / f"{job_id}.cmd"
        script_path.write_text(
            "@echo off\r\n"
            f'call "{child_path}" > "{log_path}" 2>&1\r\n'
            f'echo %ERRORLEVEL%> "{exit_path}"\r\n',
            encoding="utf-8",
        )
        argv = [os.environ.get("ComSpec", "cmd.exe"), "/c", str(script_path)]

    proc = subprocess.Popen(
        argv,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        stdin=subprocess.DEVNULL,
        cwd=cwd or None,
        env=env,
        **detached_popen_kwargs(),  # detach from the request lifecycle (setsid / DETACHED_PROCESS)
    )
    start_token = process_start_token(proc.pid)   # `B1927`: Windows only; None elsewhere

    rec = {
        "id": job_id,
        "session_id": session_id,
        "command": command,
        "status": "running",       # running | done | failed
        "pid": proc.pid,
        "started_at": time.time(),
        "ended_at": None,
        "exit_code": None,
        "max_runtime_s": max_runtime_s,
        "followed_up": False,       # has the agent been re-invoked with the result?
        "log_path": str(log_path),
        "exit_path": str(exit_path),
        **_this_copy(),
    }
    if start_token:
        rec["start_token"] = start_token
    with _changing():
        jobs = _load()
        jobs[job_id] = rec
        _save(jobs)
    return rec


WORKSTATION = "workstation"
# A workstation job's log here keeps at most this much; the rest is its
# workstation's own ring, which the terminal panel reads.
_WS_LOG_MAX_BYTES = 4_000_000


def _in_workstation(rec: Dict[str, Any]) -> bool:
    return rec.get("where") == WORKSTATION


def launch_workstation(command: str, session_id: str, *, owner: Optional[str], account: str,
                       proc_id: str, max_runtime_s: int = DEFAULT_MAX_RUNTIME_S) -> Dict[str, Any]:
    """Record a job already started in `owner`'s workstation as process
    `proc_id` (`B2323`). The caller started it; `sync_workstation` follows it."""
    _JOBS_DIR.mkdir(parents=True, exist_ok=True)
    job_id = uuid.uuid4().hex[:12]
    log_path = _JOBS_DIR / f"{job_id}.log"
    log_path.write_bytes(b"")
    rec = {
        "id": job_id,
        "session_id": session_id,
        "command": command,
        "status": "running",
        "pid": None,
        "started_at": time.time(),
        "ended_at": None,
        "exit_code": None,
        "max_runtime_s": max_runtime_s,
        "followed_up": False,
        "log_path": str(log_path),
        "exit_path": str(_JOBS_DIR / f"{job_id}.exit"),
        "where": WORKSTATION,
        "owner": owner,
        "account": account,
        "proc_id": proc_id,
        "offset": 0,
        **_this_copy(),
    }
    with _changing():
        jobs = _load()
        jobs[job_id] = rec
        _save(jobs)
    return rec


def _append_log(rec: Dict[str, Any], data: bytes) -> None:
    path = Path(rec["log_path"])
    with path.open("ab") as f:
        f.write(data)
    if path.stat().st_size > _WS_LOG_MAX_BYTES:
        keep = path.read_bytes()[-(_WS_LOG_MAX_BYTES // 2):]
        path.write_bytes(b"[earlier output dropped]\n" + keep)


async def _follow_one(rec: Dict[str, Any], now: float) -> bool:
    """Bring one workstation job's record up to date. True when it changed."""
    from src.workstation_access import workstation_for
    from src.workstation_client import WorkstationError

    try:
        client, account = workstation_for(rec.get("owner"))
    except WorkstationError as e:
        if rec.get("status") != "running":
            return False
        # The workstation was switched off or the person lost it: the job is
        # out of reach, and saying so ends it rather than leaving it running.
        _append_log(rec, f"\n[the workstation is out of reach: {e.message}]\n".encode())
        rec.update(status="failed", exit_code=-1, ended_at=now, died=True)
        return True
    pid = rec.get("proc_id")
    if rec.get("close_wanted"):
        try:
            await client.proc("proc_close", account, {"id": pid})
        except WorkstationError as e:
            if e.code != "not_found":
                raise
        rec.pop("close_wanted", None)
        return True
    if rec.get("status") != "running":
        return False
    changed = False
    try:
        for _ in range(16):   # a chatty job: at most this many reads a tick
            got = await client.proc("proc_read", account,
                                    {"id": pid, "since": int(rec.get("offset") or 0), "wait_ms": 0})
            data = base64.b64decode(got.get("data_b64") or "")
            if got.get("dropped"):
                _append_log(rec, b"\n[some output was dropped before it was read]\n")
            if data:
                _append_log(rec, data)
            if int(got.get("next") or 0) != int(rec.get("offset") or 0):
                rec["offset"] = int(got.get("next") or 0)
                changed = True
            if not got.get("running"):
                code = got.get("exit_code")
                Path(rec["exit_path"]).write_text(str(code if isinstance(code, int) else 1),
                                                   encoding="utf-8")
                return True
            if not data:
                break
    except WorkstationError as e:
        if e.code != "not_found":
            raise
        # The workstation restarted and its processes with it.
        _append_log(rec, b"\n[the workstation restarted while this job ran]\n")
        rec.update(status="failed", exit_code=-1, ended_at=now, died=True)
        return True
    if (now - rec.get("started_at", now)) > rec.get("max_runtime_s", DEFAULT_MAX_RUNTIME_S):
        rec.update(status="failed", exit_code=-1, ended_at=now, timed_out=True, close_wanted=True)
        return True
    return changed


async def sync_workstation() -> None:
    """Follow every workstation job (`B2323`): copy new output into its log,
    write its exit file when it ends, close one that was killed or ran past
    its limit. The monitor awaits this each tick before it reads the store;
    a job whose workstation cannot be asked this tick is tried again next."""
    jobs = _load()
    now = time.time()
    changed = False
    followed = set()
    for rec in jobs.values():
        if not _in_workstation(rec):
            continue
        if rec.get("status") != "running" and not rec.get("close_wanted"):
            continue
        if not _ours(rec):
            continue
        followed.add(rec.get("id"))
        try:
            changed = await _follow_one(rec, now) or changed
        except Exception as e:   # noqa: BLE001 — one job's trouble is not the others'
            logger.warning(
                "bg job %s in the workstation not followed this tick: %s", rec.get("id"), e)
    if changed:
        # Merged into what is on disk now, so a job launched meanwhile stays.
        with _changing():
            fresh = _load()
            for jid, rec in jobs.items():
                if not (jid in followed and jid in fresh):
                    continue
                if fresh[jid].get("killed") and not rec.get("killed"):
                    # Killed while this tick read it: the kill stands.
                    fresh[jid]["offset"] = rec.get("offset", 0)
                    continue
                fresh[jid] = rec
            _save(fresh)


def _read_output(rec: Dict[str, Any]) -> str:
    try:
        txt = Path(rec["log_path"]).read_text(encoding="utf-8", errors="replace")
    except Exception:
        return ""
    if len(txt) > _MAX_OUTPUT_CHARS:
        # Keep head + tail — the interesting bits are usually at both ends.
        head = txt[: _MAX_OUTPUT_CHARS // 2]
        tail = txt[-_MAX_OUTPUT_CHARS // 2:]
        txt = head + "\n…[truncated]…\n" + tail
    return txt


def _prune(jobs: Dict[str, Dict[str, Any]], now: float) -> bool:
    """Drop records (and their on-disk files) for jobs that finished, were
    followed up, and are older than the retention window. Mutates `jobs`."""
    stale = [jid for jid, rec in jobs.items()
             if rec.get("followed_up") and rec.get("ended_at")
             and (now - rec["ended_at"]) > _RETENTION_S]
    for jid in stale:
        jobs.pop(jid, None)
        for p in _JOBS_DIR.glob(f"{jid}.*"):   # .sh .cmd.sh .log .exit
            try:
                p.unlink()
            except Exception:
                pass
    return bool(stale)


def refresh() -> Dict[str, Dict[str, Any]]:
    """Reconcile every running job against disk. Marks done/failed (incl.
    timeout). Idempotent — safe to call from a poll loop. Returns the store."""
    with _changing():
        return _refresh()


def _refresh() -> Dict[str, Dict[str, Any]]:
    jobs = _load()
    changed = False
    now = time.time()
    for rec in jobs.values():
        if rec.get("status") != "running" or not _ours(rec):
            continue
        exit_path = Path(rec.get("exit_path", ""))
        if exit_path.exists():
            try:
                code = int(exit_path.read_text(encoding="utf-8", errors="replace").strip() or "1")
            except Exception:
                code = 1
            rec["exit_code"] = code
            rec["status"] = "done" if code == 0 else "failed"
            rec["ended_at"] = now
            changed = True
        elif _in_workstation(rec):
            # Followed by `sync_workstation`, which writes the exit file and
            # reaps a runaway in the workstation; no pid here to look at.
            continue
        elif (now - rec.get("started_at", now)) > rec.get("max_runtime_s", DEFAULT_MAX_RUNTIME_S):
            # Runaway / stuck — reap it but STILL surface a follow-up. `B1927`:
            # only while its pid is still the job; otherwise nothing is sent
            # and the follow-up says why.
            whose = _owned(rec)
            if whose == OWNED:
                _kill(rec.get("pid"))
            else:
                rec["not_signalled"] = whose
            rec["status"] = "failed"
            rec["exit_code"] = -1
            rec["ended_at"] = now
            rec["timed_out"] = True
            changed = True
        elif (not _pid_alive(rec.get("pid"))
              # A stopped copy's pid may be another program's here.
              or (_left_by_a_stopped_copy(rec) and _owned(rec) != OWNED)) and not exit_path.exists():
            # Process vanished without writing an exit code (killed, OOM,
            # crash). Don't leave it "running" forever.
            rec["status"] = "failed"
            rec["exit_code"] = -1
            rec["ended_at"] = now
            rec["died"] = True
            changed = True
    if _prune(jobs, now):
        changed = True
    if changed:
        _save(jobs)
    return jobs


def _kill(pid: Optional[int]) -> None:
    # Cross-platform process-tree teardown (POSIX killpg / Windows taskkill /T).
    kill_process_tree(pid)


def pending_followups() -> List[Dict[str, Any]]:
    """Finished jobs the agent hasn't been re-invoked for yet. The monitor
    drains these; mark_followed_up() flips the flag only on success."""
    jobs = refresh()
    return [r for r in jobs.values()
            if r.get("status") in ("done", "failed") and not r.get("followed_up") and _ours(r)]


def mark_followed_up(job_id: str) -> None:
    with _changing():
        jobs = _load()
        if job_id in jobs:
            jobs[job_id]["followed_up"] = True
            _save(jobs)


def get(job_id: str) -> Optional[Dict[str, Any]]:
    refresh()  # reconcile against disk so status/exit_code are current
    rec = _load().get(job_id)
    if rec:
        rec = dict(rec)
        rec["output"] = _read_output(rec)
    return rec


def list_for_session(session_id: str) -> List[Dict[str, Any]]:
    return [r for r in refresh().values() if r.get("session_id") == session_id]


def running_in(session_ids: Any) -> List[str]:
    """The ids of the jobs still going that these chats started."""
    return [jid for jid, r in refresh().items()
            if r.get("status") == "running" and r.get("session_id") in session_ids]


def kill(job_id: str) -> Optional[Dict[str, Any]]:
    """Terminate a running job's process tree and mark it killed. Returns the
    updated record, or None if the id is unknown. Idempotent: a job that already
    finished is returned unchanged. Sets followed_up so the monitor does not also
    fire an auto-continue for a job the agent deliberately stopped.

    `B1927`: the pid is signalled only while it is still this job (`_owned`).
    A pid that is gone or now another program's gets nothing and the job is
    closed with ``not_signalled``. One that cannot be identified is left
    running and unchanged, since it may still be the job and its result would
    be lost; the copy returned carries ``not_signalled`` to say so."""
    with _changing():
        return _kill_job(job_id)


def _kill_job(job_id: str) -> Optional[Dict[str, Any]]:
    jobs = _load()
    rec = jobs.get(job_id)
    if rec is None:
        return None
    if rec.get("status") == "running" and _in_workstation(rec):
        # Closed in the workstation by the monitor's next tick (`B2323`).
        rec.update(status="failed", exit_code=-1, ended_at=time.time(), followed_up=True,
                   killed=True, close_wanted=True)
        _save(jobs)
        return rec
    if rec.get("status") == "running":
        # Another copy's process has no pid here to ask about.
        whose = _owned(rec) if _ours(rec) else UNVERIFIABLE
        if whose == UNVERIFIABLE:
            return {**rec, "not_signalled": whose}
        if whose == OWNED:
            _kill(rec.get("pid"))
            rec["killed"] = True
        else:
            rec["not_signalled"] = whose
        rec["status"] = "failed"
        rec["exit_code"] = -1
        rec["ended_at"] = time.time()
        rec["followed_up"] = True
        _save(jobs)
    return rec


def result_text(rec: Dict[str, Any]) -> str:
    """Human/agent-readable summary of a finished job, for the follow-up."""
    out = _read_output(rec)
    why = not_signalled_reason(rec)   # `B1927`
    if rec.get("killed"):
        head = "Background job was killed."
    elif rec.get("timed_out"):
        head = f"Background job timed out after {rec.get('max_runtime_s')}s."
        if why:
            head += f" It was not signalled: {why}."
    elif why:
        head = f"Background job was closed without a signal: {why}."
    elif rec.get("died"):
        head = "Background job process died unexpectedly (no exit code)."
    else:
        head = f"Background job finished with exit code {rec.get('exit_code')}."
        # `B2340`. What the code means and the likely cause, from the job's own
        # log, so the follow-up turn fixes the cause rather than rerunning it.
        from src.failure_explain import explain_failure, failure_text
        why_failed = failure_text(explain_failure(rec.get("exit_code"), output=out or "",
                                                  command=rec.get("command")))
        if why_failed:
            head += "\n" + why_failed
    return f"{head}\nCommand: {rec.get('command')}\n\nOutput:\n{out or '(no output)'}"
