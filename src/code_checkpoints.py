# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checkpoints of a project in the person's workstation (`code-ide` P4, `B2323`).

Every time the agent is about to change a project, and again once it has, the
project's files are recorded in a **shadow git repository**: its own git
directory under `~/.local/share/pantheon/checkpoints/<id>/`, with the project
as its work tree. The person's own `.git` is never read, written or moved, a
project with no git at all is checkpointed the same, and `.gitignore` is
honoured because git reads it from the work tree.

From the checkpoints the Code window can show what a run changed (the review
pane), undo it, redo it, and put the project back as it was before any one
message (`restore`). Restoring first records the project as it is now, so a
restore can itself be undone.

Everything runs in the person's workstation, as the person, through the
daemon's `exec` (`WorkstationClient.exec`) — nothing here touches Pantheon's
own machine.

Each checkpoint is a commit whose message carries trailers the list reads
back: `Pantheon-Session`, `Pantheon-Message`, `Pantheon-Tool`, `Pantheon-When`
(`before` the tool ran, `after` it, or `restore`), and `Pantheon-Agent`
(`code-ide` P11, `B2331`): which agent's tool it was, the id the Code window
names in its reload line and its review pane. A checkpoint with none is the
Code chat's own agent, or a person's.
"""
from __future__ import annotations

import asyncio
import contextlib
import hashlib
import posixpath
import re
import shlex
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

from src.workstation_client import WorkstationError

#: Where the shadow repositories live, under the account's home.
CHECKPOINT_DIR = ".local/share/pantheon/checkpoints"
#: How many checkpoints `list_checkpoints` returns at most.
LIST_MAX = 200
#: The tools whose call can change a project's files, checkpointed around.
#: `bash` and `python` can write anything; the file tools are what they say.
WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch", "bash", "python"})
#: The largest diff the review pane is handed, in characters.
DIFF_MAX_CHARS = 2_000_000
#: A checkpoint id is a full commit name.
_SHA = re.compile(r"^[0-9a-f]{40}$")
_TRAILER = re.compile(r"^Pantheon-(Session|Message|Tool|When|Agent): (.*)$", re.M)
_SEP = "\x1e"
_FIELD = "\x1f"


class CheckpointError(Exception):
    """A checkpoint could not be made or read; `message` is for the person."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.message = message
        self.status = status


def repo_id(project: str) -> str:
    """The shadow repository's folder name for a project: stable, no path in it."""
    return hashlib.sha256(project.rstrip("/").encode("utf-8")).hexdigest()[:24]


def git_dir(home: str, project: str) -> str:
    return posixpath.join(home, CHECKPOINT_DIR, repo_id(project))


def _clean(value: Any, limit: int = 200) -> str:
    """A trailer value: one line, printable, bounded."""
    text = re.sub(r"[\x00-\x1f\x7f]+", " ", str(value or "")).strip()
    return text[:limit]


def _git(gdir: str, project: str) -> str:
    # `-c core.hooksPath=/dev/null`: no hook of the project's runs, and the
    # shadow repository has none of its own. `safe.directory`: the work tree
    # is the person's own folder, run as the person; this only quiets git
    # when the folder's owner differs (a mounted projects folder).
    return ("git --git-dir=" + shlex.quote(gdir) + " --work-tree=" + shlex.quote(project)
            + " -c core.hooksPath=/dev/null -c core.fsmonitor=false"
            + " -c commit.gpgsign=false -c core.autocrlf=false"
            + " -c core.quotepath=false -c safe.directory='*'"
            + " -c user.name=Pantheon -c user.email=checkpoints@pantheon.invalid")


async def _run(client, account: str, command: str, *, cwd: str, timeout_s: float = 60.0,
               stdin: Optional[str] = None) -> Dict:
    try:
        got = await client.exec(account, command, cwd=cwd, timeout_s=timeout_s, stdin=stdin,
                                env={"GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"})
    except WorkstationError as e:
        raise CheckpointError(e.message, 503 if e.code == "unavailable" else 400)
    if got.get("timed_out"):
        raise CheckpointError("The checkpoint took too long; the project may be very large.", 504)
    return got


async def _ensure(client, account: str, home: str, project: str) -> str:
    gdir = git_dir(home, project)
    script = (
        f"set -e; if [ ! -f {shlex.quote(gdir)}/HEAD ]; then "
        f"mkdir -p {shlex.quote(gdir)} && git init -q --bare {shlex.quote(gdir)} && "
        f"git --git-dir={shlex.quote(gdir)} config core.bare false && "
        # The project's own .git is a folder in the work tree; never record it.
        f"mkdir -p {shlex.quote(gdir)}/info && printf '.git\\n' > {shlex.quote(gdir)}/info/exclude; fi"
    )
    got = await _run(client, account, script, cwd=project)
    if got.get("exit_code") != 0:
        raise CheckpointError("Checkpoints could not be set up in your workstation: "
                              + (got.get("stderr") or "").strip()[:300], 500)
    return gdir


class Writes(NamedTuple):
    """Whose the changes are that a mark finds: they wait for Accept or Deny as
    this agent's. `written`: full paths a tool of its named."""
    agent: str
    session: str = ""
    written: Iterable[str] = ()


_marks: Dict[Tuple[str, str], Tuple[Any, asyncio.Lock]] = {}


def _one_at_a_time(account: str, project: str) -> asyncio.Lock:
    """One mark of a project at a time. Two share the shadow repository's index:
    the second found it locked, and noted nothing."""
    key, loop = (account, project.rstrip("/")), asyncio.get_running_loop()
    if _marks.get(key, (None,))[0] is not loop:
        _marks[key] = (loop, asyncio.Lock())
    return _marks[key][1]


async def checkpoint(client, account: str, home: str, project: str, *, when: str,
                     session: str = "", message: Any = "", tool: str = "",
                     force: bool = False, agent: Any = "", noted: bool = False,
                     only: Optional[List[str]] = None,
                     writes: Optional[Writes] = None) -> Optional[Dict]:
    """Record the project now. Returns the checkpoint, or None when nothing
    changed since the last one (no commit is made then) — unless `force`, for
    a mark that has to be in the history even when the files are the same (a
    message's start, a revert).

    `B2943`: a mark takes in whatever is there, so what an outside agent at work
    in the project has written so far is noted as its own first, whoever makes
    the mark. Not for a tool's `after`, whose changes were noted just before it,
    nor where the caller has done it (`noted`). `only` records just those files
    (paths in the project), for a save by the person while an agent works.

    With `writes`, what the mark finds changed goes on the pending list first, and
    then exactly that is recorded: a file written between the two would otherwise
    be recorded and never listed. Read as `added`, the files newly pending. A list
    that can't be kept leaves the project unmarked, so the next look finds the
    same changes. A mark that names no writer is as careful for an outside agent
    at work in the project."""
    from src.agent_tools.git_tools import outside_only
    from src import code_acp
    if not noted and when != "after":
        await code_acp.settle(account, project)
    g = _git(git_dir(home, project), project)
    body = (f"{_clean(when, 20)}: {_clean(tool, 60) or 'checkpoint'}\n\n"
            f"Pantheon-Session: {_clean(session, 120)}\n"
            f"Pantheon-Message: {_clean(message, 40)}\n"
            f"Pantheon-Tool: {_clean(tool, 60)}\n"
            f"Pantheon-When: {_clean(when, 20)}\n"
            + (f"Pantheon-Agent: {_clean(agent, 120)}\n" if _clean(agent, 120) else ""))
    if only is None:
        stage = f"{g} add -A . >/dev/null 2>&1 || {g} add -A --ignore-errors . >/dev/null 2>&1 || true; "
    else:
        stage = "".join(f"{g} --literal-pathspecs add -A -- {shlex.quote(p)} >/dev/null 2>&1 || true; "
                        for p in only)
    added: List[str] = []
    async with _one_at_a_time(account, project):
        await _ensure(client, account, home, project)   # two first marks at once set it up halfway
        # Asked here and not before the wait: one may have started meanwhile.
        worker = (code_acp.at_work_in(account, project)
                  if writes is None and only is None and when not in ("after", "person") else None)
        if worker is not None:
            writes = worker.writes()
        if only is not None:   # nothing else that was looked at goes in with them
            stage = f"{g} rev-parse -q --verify HEAD >/dev/null && {g} reset -q >/dev/null 2>&1; " + stage
        elif writes is not None:
            looked = await _run(client, account, outside_only(g, project) + stage + (
                f"if {g} rev-parse -q --verify HEAD >/dev/null; "
                f"then {g} diff --cached --no-renames --name-status -z HEAD; fi"), cwd=project, timeout_s=120.0)
            if looked.get("exit_code") != 0:
                raise CheckpointError("What changed could not be read: "
                                      + (looked.get("stderr") or "").strip()[:300], 500)
            from src import code_pending
            try:
                added = await code_pending.note_agent_writes(
                    client, account, home, project, agent=writes.agent, session=writes.session,
                    written=writes.written, changes=looked.get("stdout") or "")
            except Exception as e:  # noqa: BLE001 — whatever kept it, nothing is recorded unlisted
                raise CheckpointError(f"What an agent changed could not be listed for you ({type(e).__name__}), "
                                      "so nothing was recorded.", 503)
            stage = ""   # what was looked at, and nothing written since
        row = await _commit(client, account, project, g, stage, body, force)
    if worker is not None:
        await worker.wrote(added)
    if row is None:
        return None
    return {"id": row, "when": when, "session": _clean(session, 120), "message": _clean(message, 40),
            "tool": _clean(tool, 60), "agent": _clean(agent, 120), "added": added}


async def _commit(client, account: str, project: str, g: str, stage: str, body: str, force: bool) -> Optional[str]:
    """Record what is staged (after `stage`); the commit, or None for no change."""
    from src.agent_tools.git_tools import outside_only
    script = outside_only(g, project) + stage + (
        f"if {'false' if force else 'true'} && {g} rev-parse -q --verify HEAD >/dev/null "
        f"&& {g} diff --cached --quiet HEAD; "
        f"then echo SAME; else {g} commit -q --no-verify --allow-empty -F - && {g} rev-parse HEAD; fi"
    )
    got = await _run(client, account, script, cwd=project, timeout_s=120.0, stdin=body)
    out = (got.get("stdout") or "").strip()
    if got.get("exit_code") != 0:
        raise CheckpointError("A checkpoint could not be recorded: "
                              + (got.get("stderr") or "").strip()[:300], 500)
    if out.endswith("SAME"):
        return None
    sha = out.splitlines()[-1].strip() if out else ""
    if not _SHA.match(sha):
        raise CheckpointError("A checkpoint was recorded but git did not name it.", 500)
    return sha


def _parse_log(text: str) -> List[Dict]:
    out = []
    for rec in text.split(_SEP):
        rec = rec.strip("\n")
        if not rec:
            continue
        parts = rec.split(_FIELD)
        if len(parts) < 4:
            continue
        sha, parent, stamp, body = parts[0], parts[1], parts[2], _FIELD.join(parts[3:])
        if not _SHA.match(sha):
            continue
        meta = {k.lower(): v.strip() for k, v in _TRAILER.findall(body)}
        out.append({"id": sha, "parent": parent.split(" ")[0] if parent else "",
                    "at": int(stamp) if stamp.isdigit() else 0,
                    "session": meta.get("session", ""), "message": meta.get("message", ""),
                    "tool": meta.get("tool", ""), "when": meta.get("when", ""),
                    "agent": meta.get("agent", "")})
    return out


def _without_reverted(rows: List[Dict]) -> List[Dict]:
    """Rows newest first, less what a revert undid. A chat reverted to its
    message N drops its own checkpoints made after message N started (the
    `message` mark for N stays: it is where the revert went back to); another
    chat's checkpoints are untouched, since a revert is one chat's."""
    out: List[Dict] = []
    dropping: Dict[str, str] = {}   # session -> the message number to stop at
    for row in rows:
        sess = row["session"]
        if sess in dropping:
            if row["when"] == "message" and row["message"] == dropping[sess]:
                del dropping[sess]
                out.append(row)
            continue
        out.append(row)
        if row["when"] == "revert" and sess and row["message"]:
            dropping[sess] = row["message"]
    return out


async def list_checkpoints(client, account: str, home: str, project: str, *,
                           session: Optional[str] = None, limit: int = LIST_MAX) -> List[Dict]:
    """The project's checkpoints, newest first; only one chat's with `session`."""
    gdir = git_dir(home, project)
    g = _git(gdir, project)
    # One chat's marks are read from further back (`B2441`): with several
    # lanes and agents at work, its own message's mark can be hundreds of
    # checkpoints behind the newest.
    n = LIST_MAX * 5 if session else max(1, min(int(limit), LIST_MAX * 5))
    script = (f"[ -f {shlex.quote(gdir)}/HEAD ] || exit 0; "
              f"{g} rev-parse -q --verify HEAD >/dev/null || exit 0; "
              f"{g} log -n {n} --format='%H{_FIELD}%P{_FIELD}%ct{_FIELD}%B{_SEP}'")
    got = await _run(client, account, script, cwd=project)
    if got.get("exit_code") != 0:
        raise CheckpointError("The checkpoints could not be read: "
                              + (got.get("stderr") or "").strip()[:300], 500)
    rows = _without_reverted(_parse_log(got.get("stdout") or ""))
    if session:
        rows = [r for r in rows if r["session"] == session]
    return rows[:max(1, min(int(limit), LIST_MAX))]


def _check_id(value: Any, name: str = "checkpoint") -> str:
    if not isinstance(value, str) or not _SHA.match(value):
        raise CheckpointError(f"“{name}” names a checkpoint.")
    return value


def _authors(text: str) -> Dict[str, List[Dict[str, str]]]:
    """`git log --name-only` of `after` checkpoints read as path -> who wrote
    it: each `{agent, session}` once, newest first."""
    out: Dict[str, List[Dict[str, str]]] = {}
    for rec in text.split(_SEP):
        body, _, names = rec.partition(_FIELD)
        meta = {k.lower(): v.strip() for k, v in _TRAILER.findall(body)}
        if meta.get("when") != "after":
            continue
        who = {"agent": meta.get("agent", ""), "session": meta.get("session", "")}
        for path in names.split("\n"):
            path = path.strip()
            if path and who not in out.setdefault(path, []):
                out[path].append(who)
    return out


async def authors(client, account: str, home: str, project: str, base: str,
                  head: Optional[str] = None) -> Dict[str, List[Dict[str, str]]]:
    """`code-ide` P11 (`B2331`). Which agent's tool wrote each file changed
    since checkpoint `base`: path -> `[{agent, session}]`, newest first. A
    file a person changed between tools has no `after` checkpoint of its own
    and so no agent here."""
    base = _check_id(base, "base")
    tip = _check_id(head, "head") if head is not None else "HEAD"
    gdir = git_dir(home, project)
    g = _git(gdir, project)
    got = await _run(client, account,
                     f"{g} log -n {LIST_MAX * 5} --format='{_SEP}%B{_FIELD}' --name-only {base}..{tip}",
                     cwd=project)
    if got.get("exit_code") != 0:
        return {}
    return _authors(got.get("stdout") or "")


#: How far back `recent_writes` looks, in seconds, at most.
RECENT_MAX_S = 600


async def recent_writes(client, account: str, home: str, project: str, *,
                        seconds: int = 120) -> List[Dict[str, Any]]:
    """`code-ide` P11 (`B2331`). The tools that wrote files in the project in
    the last `seconds`, newest first: `{agent, session, tool, at, files}`
    each, from their `after` checkpoints. What the Code window's strip, its
    tab badges and its reload line say about who is changing what."""
    seconds = max(1, min(int(seconds), RECENT_MAX_S))
    gdir = git_dir(home, project)
    g = _git(gdir, project)
    script = (f"[ -f {shlex.quote(gdir)}/HEAD ] || exit 0; "
              f"{g} rev-parse -q --verify HEAD >/dev/null || exit 0; "
              f"{g} log -n {LIST_MAX} --since='{seconds} seconds ago' "
              f"--format='{_SEP}%ct{_FIELD}%B{_FIELD}' --name-only")
    got = await _run(client, account, script, cwd=project)
    if got.get("exit_code") != 0:
        return []
    out = []
    for rec in (got.get("stdout") or "").split(_SEP):
        parts = rec.split(_FIELD)
        if len(parts) < 3:
            continue
        stamp, body, names = parts[0].strip(), parts[1], parts[2]
        meta = {k.lower(): v.strip() for k, v in _TRAILER.findall(body)}
        if meta.get("when") != "after":
            continue
        files = [n.strip() for n in names.split("\n") if n.strip()]
        out.append({"agent": meta.get("agent", ""), "session": meta.get("session", ""),
                    "tool": meta.get("tool", ""), "at": int(stamp) if stamp.isdigit() else 0,
                    "files": files[:50]})
    return out


async def diff(client, account: str, home: str, project: str, base: str,
               head: Optional[str] = None, *, names_only: bool = False) -> Dict:
    """What changed from checkpoint `base` to `head` (or to the files now):
    each file's status and both texts, for the review pane — or, with
    `names_only`, only which files and how (the chat's "3 files changed")."""
    base = _check_id(base, "base")
    gdir = git_dir(home, project)
    from src.agent_tools.git_tools import outside_only
    g = _git(gdir, project)
    if head is not None:
        head = _check_id(head, "head")
        target = head
        names = f"{g} diff --no-renames --name-status -z {base} {head}"
    else:
        target = None
        # The files now: stage them in a throwaway index so nothing the
        # person sees moves.
        names = (f"export GIT_INDEX_FILE={shlex.quote(gdir)}/index.review; "
                 f"{g} read-tree {base} && {{ " + outside_only(g, project) + f"{g} add -A . >/dev/null 2>&1; }}; "
                 f"{g} diff --cached --no-renames --name-status -z {base}")
    got = await _run(client, account, names, cwd=project)
    if got.get("exit_code") != 0:
        raise CheckpointError("That checkpoint is not in this project's history.", 404)
    raw = (got.get("stdout") or "").split("\x00")
    files = []
    for i in range(0, len(raw) - 1, 2):
        status, path = raw[i].strip(), raw[i + 1]
        if status and path:
            files.append({"path": path, "status": status[0]})
    if names_only:
        return {"base": base, "head": head or "", "files": files, "more": 0}
    total = 0
    for f in files[:400]:
        q = shlex.quote(f["path"])
        before_cmd = f"{g} show {base}:{q} 2>/dev/null" if f["status"] != "A" else "true"
        if f["status"] == "D":
            after_cmd = "true"
        elif target:
            after_cmd = f"{g} show {target}:{q} 2>/dev/null"
        else:
            after_cmd = f"cat -- {shlex.quote(posixpath.join(project, f['path']))} 2>/dev/null"
        both = await _run(client, account,
                          f"{before_cmd} | head -c 1000001; printf '{_SEP}'; {after_cmd} | head -c 1000001",
                          cwd=project)
        text = both.get("stdout") or ""
        before, _, after = text.partition(_SEP)
        binary = "\x00" in before or "\x00" in after
        too_big = len(before) > 1_000_000 or len(after) > 1_000_000
        total += len(before) + len(after)
        if binary or too_big or total > DIFF_MAX_CHARS:
            f.update({"binary": binary, "too_big": too_big or total > DIFF_MAX_CHARS})
            continue
        f.update({"before": before, "after": after})
    by = await authors(client, account, home, project, base, head)
    for f in files:
        f["by"] = by.get(f["path"], [])
    return {"base": base, "head": head or "", "files": files, "more": max(0, len(files) - 400)}


def split_kept(changed: List[str], who: Dict[str, List[Dict[str, str]]],
               keep_sessions: List[str]) -> Dict[str, List[str]]:
    """`code-ide` P24 (`B2438`). Which of the files `changed` since a restore's
    target go back, with other chats still at work in the project: a file only
    those chats' tools wrote is `kept` (theirs, not this chat's to undo); one
    they and someone else both wrote is `shared` and kept too, since putting it
    back would undo their part; every other file is `restore`d, as a restore
    with no other chats would."""
    keep = {s for s in keep_sessions if s}
    out: Dict[str, List[str]] = {"restore": [], "kept": [], "shared": []}
    for path in changed:
        sessions = {w.get("session", "") for w in who.get(path, [])}
        theirs = sessions & keep
        if theirs and not (sessions - keep):
            out["kept"].append(path)
        elif theirs:
            out["shared"].append(path)
        else:
            out["restore"].append(path)
    return out


async def restore(client, account: str, home: str, project: str, target: str, *,
                  session: str = "", paths: Optional[List[str]] = None,
                  revert_message: Optional[int] = None,
                  keep_sessions: Optional[List[str]] = None) -> Dict:
    """Put the project's files back as they were at `target` — every file, or
    only `paths`. The project as it is now is recorded first, so the restore
    can be undone; that checkpoint's id comes back as `undo`.

    With `revert_message`, this is the chat `session` going back to before
    its message N: the mark recorded first is a `revert` to N, and the chat's
    checkpoints after message N started stop being listed
    (`_without_reverted`).

    `keep_sessions` (`code-ide` P24, `B2438`) names the project's other chats
    still open in the Code window: what only they wrote since `target` stays,
    and so does what they and this chat both wrote (`split_kept`), listed back
    as `kept` and `shared`."""
    target = _check_id(target, "to")
    if revert_message is not None:
        if (isinstance(revert_message, bool) or not isinstance(revert_message, int)
                or revert_message < 1 or not session):
            raise CheckpointError("A revert names the chat and its message, counted from 1.")
    if paths is not None:
        if (not isinstance(paths, list) or not paths or len(paths) > 500
                or not all(isinstance(p, str) and p and not p.startswith("/")
                           and ".." not in p.split("/") and "\x00" not in p for p in paths)):
            raise CheckpointError("“paths” lists files from the project's folder.")
    if revert_message is not None:
        before = await checkpoint(client, account, home, project, when="revert", session=session,
                                  message=revert_message, tool="before revert", force=True)
    else:
        before = await checkpoint(client, account, home, project, when="restore", session=session,
                                  tool="before restore")
    gdir = git_dir(home, project)
    g = _git(gdir, project)
    split = None
    if paths is None and keep_sessions:
        now = (before or {}).get("id") or "HEAD"
        names = await _run(client, account,
                           f"{g} cat-file -e {target}^{{commit}} || exit 3; "
                           f"{g} diff -z --name-only --no-renames {target} {now}", cwd=project)
        if names.get("exit_code") != 0:
            raise CheckpointError("The project could not be put back to that checkpoint: it is not in "
                                  "this project's history.", 404)
        changed = [n for n in (names.get("stdout") or "").split("\0") if n]
        logged = await _run(client, account,
                            f"{g} log -n {LIST_MAX * 5} --format='{_SEP}%B{_FIELD}' --name-only --no-renames "
                            f"{target}..{now}", cwd=project)
        who = _authors(logged.get("stdout") or "") if logged.get("exit_code") == 0 else {}
        split = split_kept(changed, who, list(keep_sessions))
        paths = split["restore"]
        if not paths:
            head = await _run(client, account, f"{g} rev-parse -q --verify HEAD", cwd=project)
            return {"restored": target, "paths": [], "kept": split["kept"], "shared": split["shared"],
                    "undo": (before or {}).get("id") or (head.get("stdout") or "").strip()}
    if paths is None:
        # The index holds the files now (the checkpoint above added them), so
        # read-tree -u removes what the target did not have and writes what
        # it did. Ignored files are left alone.
        script = f"{g} cat-file -e {target}^{{commit}} && {g} read-tree -u --reset {target}"
    else:
        quoted = " ".join(shlex.quote(p) for p in paths)
        script = (f"{g} cat-file -e {target}^{{commit}} || exit 3; "
                  f"for p in {quoted}; do "
                  f"if {g} cat-file -e {target}:\"$p\" 2>/dev/null; then {g} checkout {target} -- \"$p\" || exit 4; "
                  f"else rm -f -- \"$p\"; fi; done")
    async with _one_at_a_time(account, project):
        got = await _run(client, account, script, cwd=project, timeout_s=120.0)
    if got.get("exit_code") != 0:
        raise CheckpointError("The project could not be put back to that checkpoint: "
                              + ((got.get("stderr") or "").strip()[:300] or "it is not in this "
                                 "project's history."), 404 if got.get("exit_code") in (1, 3, 128) else 500)
    head = await _run(client, account, f"{g} rev-parse -q --verify HEAD", cwd=project)
    out = {"restored": target, "paths": paths or [], "undo": (before or {}).get("id")
           or (head.get("stdout") or "").strip()}
    if split is not None:
        out["kept"], out["shared"] = split["kept"], split["shared"]
    return out


__all__ = ["CheckpointError", "Writes", "CHECKPOINT_DIR", "WRITE_TOOLS", "LIST_MAX", "DIFF_MAX_CHARS",
           "checkpoint", "list_checkpoints", "diff", "restore", "repo_id", "git_dir", "split_kept"]
