# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pending changes: accept or deny what an agent wrote, and say why
(`code-ide` P14, `B2334`).

Each file an agent changes since the person last looked has a **base**: the
text as the person last accepted it (the file before the agent's first
unreviewed write). What differs between the base and the file now is the
agent's pending change, shown in the editor hunk by hunk with Accept and
Deny. Accepting a hunk moves it into the base; when the base is the file, the
file leaves the list. The person's own typing is folded into the base by the
editor as they type, so it never shows as the agent's.

A deny is never a deletion. It asks why, and the answer is one of:

  * **a reason**, which goes to the agent as feedback on those lines (`deny`
    records it and words the message the Code chat sends), and the agent
    revises them in place: the revision shows as the same hunk, still pending;
  * **"I'll fix it myself"**, which accepts the lines as they are and puts
    them on the person's own list (`mine`): every turn after, the agent is
    told to leave them alone (`context_text`), until the person edits them or
    clears the entry;
  * **"Put the old lines back"**, the one choice that removes the agent's
    lines, made by the editor itself as the person's own edit.

The record lives in the person's own workstation, beside the project's
checkpoints (`code_checkpoints.git_dir`), as `pantheon-pending.json`: it
outlives a restart, and nobody but the account's owner reaches it.
"""
from __future__ import annotations

import asyncio
import difflib
import hashlib
import json
import logging
import posixpath
import shlex
import time
import uuid
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

STATE_FILE = "pantheon-pending.json"
#: The most files the list keeps; the oldest beyond it are dropped (accepted).
FILES_MAX = 300
#: The largest base kept, in bytes; a bigger file is shown through the review pane.
BASE_MAX_BYTES = 2_000_000
MINE_MAX = 200
ASKS_MAX = 100
REASON_MAX = 2000
LINES_MAX = 6000
#: Folders a command fills on its own (caches, installed packages, build
#: output): what `pytest`, `npm install` or a build writes there is not the
#: agent's change to review, and a test run rewrites some of it every time, so
#: an accepted file would come straight back (`code-ide` P26, `B2440`). A file
#: an agent's file tool names is noted wherever it is.
GENERATED_DIRS = frozenset({
    "__pycache__", ".pytest_cache", ".mypy_cache", ".ruff_cache", ".hypothesis", ".tox", ".nox",
    "node_modules", ".npm", ".pnpm-store", ".yarn", ".next", ".nuxt", ".svelte-kit", ".turbo",
    ".parcel-cache", ".angular", ".gradle", ".dart_tool", ".venv", "venv", ".cache", "coverage",
    "htmlcov", ".eggs", "target", ".terraform",
})
#: Files a command writes beside the work (lockstep caches and reports).
GENERATED_FILES = frozenset({".coverage", ".DS_Store", "Thumbs.db", ".eslintcache", "npm-debug.log",
                             "yarn-error.log", "tsconfig.tsbuildinfo"})

_locks: Dict[Tuple[str, str], asyncio.Lock] = {}
_loops: Dict[Tuple[str, str], Any] = {}


class PendingError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _norm(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")


def generated(rel: str) -> bool:
    """Whether `rel` is something a command made rather than a change to review."""
    parts = [p for p in rel.split("/") if p]
    if not parts:
        return False
    name = parts[-1]
    return (name in GENERATED_FILES or name.endswith((".pyc", ".pyo"))
            or name.endswith(".egg-info") or any(p in GENERATED_DIRS or p.endswith(".egg-info")
                                                  for p in parts[:-1]))


def _lock(account: str, project: str) -> asyncio.Lock:
    key = (account, project)
    loop = asyncio.get_running_loop()
    if _loops.get(key) is not loop:
        _loops[key] = loop
        _locks[key] = asyncio.Lock()
    return _locks[key]


def _empty() -> Dict[str, Any]:
    return {"files": {}, "mine": [], "asks": []}


def _path_of(home: str, project: str) -> str:
    from src.code_checkpoints import git_dir
    return posixpath.join(git_dir(home, project), STATE_FILE)


async def _load(client, account: str, home: str, project: str) -> Dict[str, Any]:
    from src.workstation_client import WorkstationError
    try:
        got = await client.read(account, _path_of(home, project), max_bytes=64_000_000)
    except WorkstationError as e:
        if e.code == "not_found":
            return _empty()
        raise
    try:
        data = json.loads(got["data"].decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        logger.warning("pending changes for a project could not be read; starting afresh")
        return _empty()
    if not isinstance(data, dict):
        return _empty()
    out = _empty()
    files = data.get("files")
    if isinstance(files, dict):
        for rel, f in files.items():
            if isinstance(rel, str) and isinstance(f, dict) and isinstance(f.get("base"), str):
                out["files"][rel] = {
                    "base": f["base"],
                    "by": [str(x)[:120] for x in (f.get("by") or []) if isinstance(x, str)][:8],
                    "session": str(f.get("session") or "")[:120],
                    "at": float(f.get("at") or 0),
                    "last": float(f.get("last") or f.get("at") or 0),
                    "new": bool(f.get("new")),
                }
    for key, cap in (("mine", MINE_MAX), ("asks", ASKS_MAX)):
        rows = data.get(key)
        if isinstance(rows, list):
            out[key] = [r for r in rows if isinstance(r, dict) and isinstance(r.get("id"), str)][-cap:]
    return out


async def _save(client, account: str, home: str, project: str, state: Dict[str, Any]) -> None:
    if len(state["files"]) > FILES_MAX:
        keep = sorted(state["files"].items(), key=lambda kv: kv[1].get("at", 0))[-FILES_MAX:]
        state["files"] = dict(keep)
    state["mine"] = state["mine"][-MINE_MAX:]
    state["asks"] = state["asks"][-ASKS_MAX:]
    body = json.dumps(state, ensure_ascii=False).encode("utf-8")
    await client.write(account, _path_of(home, project), body, make_dirs=True)


async def _read_text(client, account: str, full: str) -> Optional[str]:
    """The file's text now; "" when it isn't there; None when it isn't text."""
    from src.workstation_client import WorkstationError
    try:
        got = await client.read(account, full, max_bytes=BASE_MAX_BYTES + 1)
    except WorkstationError as e:
        if e.code == "not_found":
            return ""
        raise
    data: bytes = got["data"]
    if got.get("truncated") or len(data) > BASE_MAX_BYTES or b"\0" in data[:8000]:
        return None
    try:
        return _norm(data.decode("utf-8"))
    except UnicodeDecodeError:
        return None


# ── what an agent wrote (`run_in_workstation`) ───────────────────────────────

async def note_agent_writes(client, account: str, home: str, project: str, *,
                            agent: Optional[str], session: Optional[str],
                            written: Iterable[str] = ()) -> List[str]:
    """After an agent's tool, before the checkpoint that records it: each file
    in `project` that differs from the last checkpoint (the project as it was
    before the tool) gets a base, unless it has one already. Returns the files
    newly pending. Run under the shadow repository, as the person. What a
    command generated (`generated`) is left out, unless the tool wrote it by
    name (`written`, full paths)."""
    from src import code_checkpoints as C
    from src.agent_tools.git_tools import outside_only
    gdir = C.git_dir(home, project)
    g = C._git(gdir, project)
    got = await C._run(client, account,
                       f"export GIT_INDEX_FILE={shlex.quote(gdir)}/index.pending; "
                       f"{g} read-tree HEAD && {{ " + outside_only(g, project) + f"{g} add -A . >/dev/null 2>&1; }}; "
                       f"{g} diff --cached --no-renames --name-status -z HEAD",
                       cwd=project)
    if got.get("exit_code") != 0:
        return []
    raw = (got.get("stdout") or "").split("\x00")
    changed: List[Tuple[str, str]] = []
    for i in range(0, len(raw) - 1, 2):
        status, rel = raw[i].strip(), raw[i + 1]
        if status and rel and status[0] in "AM":
            changed.append((status[0], rel))
    inside = project.rstrip("/") + "/"
    named = {w[len(inside):] for w in written if isinstance(w, str) and w.startswith(inside)}
    changed = [(st_, rel) for st_, rel in changed if rel in named or not generated(rel)]
    if not changed:
        return []
    who = str(agent or "chat")[:120]
    added: List[str] = []
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        for status, rel in changed[:FILES_MAX]:
            entry = state["files"].get(rel)
            if entry is not None:
                if who not in entry["by"]:
                    entry["by"] = (entry["by"] + [who])[-8:]
                entry["last"] = time.time()   # a denial before this is answered
                continue
            if status == "A":
                base, new = "", True
            else:
                shown = await C._run(client, account,
                                     f"{g} show HEAD:{shlex.quote(rel)} 2>/dev/null | head -c {BASE_MAX_BYTES + 1}",
                                     cwd=project)
                text = shown.get("stdout") or ""
                if len(text) > BASE_MAX_BYTES or "\x00" in text[:8000]:
                    continue   # not text, or too big: the review pane shows it
                base, new = _norm(text), False
            now = time.time()
            state["files"][rel] = {"base": base, "by": [who], "session": str(session or "")[:120],
                                   "at": now, "last": now, "new": new}
            added.append(rel)
        if changed:
            await _save(client, account, home, project, state)
    return added


# ── what the window asks ─────────────────────────────────────────────────────

def line_counts(base: str, now: str) -> Tuple[int, int]:
    """`B2527`. `(removed, added)`: the lines the pending change takes out of
    `base` and puts into `now`, as a line diff counts them. The file tree shows
    it beside the file (`-23 / +459`) until every hunk is accepted or denied."""
    a = base.splitlines()
    b = now.splitlines()
    removed = added = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=len(a) + len(b) > 4000).get_opcodes():
        if tag in ("replace", "delete"):
            removed += i2 - i1
        if tag in ("replace", "insert"):
            added += j2 - j1
    return removed, added


async def listing(client, account: str, home: str, project: str) -> Dict[str, Any]:
    """Every pending file with its base, and the person's own list. A file whose
    text now is its base again (the agent's change undone, or all accepted)
    leaves the list here, and so does an entry of the person's own whose lines
    are no longer in the file: they edited them, which was the fix."""
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        files = []
        gone = []
        for rel, f in sorted(state["files"].items(), key=lambda kv: -kv[1].get("at", 0)):
            now = await _read_text(client, account, posixpath.join(project, rel))
            if now is None:
                gone.append(rel)
                continue
            if now == f["base"]:
                gone.append(rel)
                continue
            removed, added = line_counts(f["base"], now)
            files.append({"path": rel, "base": f["base"], "base_sha": _sha(f["base"]),
                          "removed": removed, "added": added,
                          "now_sha": _sha(now), "by": f["by"], "session": f["session"],
                          "new": f["new"], "at": f["at"], "last": f["last"]})
        texts: Dict[str, Optional[str]] = {}
        mine = []
        for r in state["mine"]:
            rel = str(r.get("path") or "")
            if rel not in texts:
                texts[rel] = await _read_text(client, account, posixpath.join(project, rel))
            now = texts[rel]
            if now is not None and str(r.get("text") or "") and str(r.get("text")) in now:
                mine.append(r)
        if gone or len(mine) != len(state["mine"]):
            for rel in gone:
                state["files"].pop(rel, None)
            state["mine"] = mine
            await _save(client, account, home, project, state)
        return {"files": files, "mine": state["mine"], "asks": state["asks"][-20:]}


async def set_base(client, account: str, home: str, project: str, rel: str, *,
                   base: Any, expect: Any, done: bool = False) -> Dict[str, Any]:
    """The editor's new base for `rel` (hunks accepted, or the person's typing
    folded in), taken only over the base the editor last read (`expect`, its
    sha256): a base someone else moved meanwhile is refused (409), and the
    editor reads it again. `done`: the editor has no hunk left, every change
    accepted, so the file leaves the list even when what it holds isn't saved
    yet (`B2440`): kept on, the list would bring the file back with the
    person's unsaved typing shown as the agent's."""
    if not isinstance(base, str) or len(base.encode("utf-8")) > BASE_MAX_BYTES:
        raise PendingError(400, "“base” is the file's text as accepted.")
    base = _norm(base)
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        f = state["files"].get(rel)
        if f is None:
            return {"pending": False}
        if expect != _sha(f["base"]):
            raise PendingError(409, "Someone else accepted changes in this file; read it again.")
        now = await _read_text(client, account, posixpath.join(project, rel))
        if done or (now is not None and now == base):
            state["files"].pop(rel)
            pending = False
        else:
            f["base"] = base
            pending = True
        await _save(client, account, home, project, state)
        return {"pending": pending, "base_sha": _sha(base)}


async def note_inline(client, account: str, home: str, project: str, rel: str, *,
                      base: Any, by: str) -> Dict[str, Any]:
    """A Ctrl+K edit (`code-ide` P15, `B2335`) waits for the person like an
    agent's: `rel` gets `base` (the file as the editor had it before the edit)
    unless it already has a base, which stays, and `by` joins its writers."""
    if not isinstance(base, str) or len(base.encode("utf-8")) > BASE_MAX_BYTES:
        raise PendingError(400, "“base” is the file's text before the edit.")
    who = str(by or "")[:120]
    if not who:
        raise PendingError(400, "Name who made the edit.")
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        now = time.time()
        entry = state["files"].get(rel)
        if entry is not None:
            if who not in entry["by"]:
                entry["by"] = (entry["by"] + [who])[-8:]
            entry["last"] = now
        else:
            if len(state["files"]) >= FILES_MAX:
                raise PendingError(409, "Too many files wait for you already: accept or deny some first.")
            entry = {"base": _norm(base), "by": [who], "session": "", "at": now, "last": now, "new": False}
            state["files"][rel] = entry
        await _save(client, account, home, project, state)
        return {"pending": True, "base_sha": _sha(entry["base"])}


async def accept_all(client, account: str, home: str, project: str,
                     rels: Iterable[str]) -> Dict[str, Any]:
    """Every pending change in `rels` accepted as the files are now."""
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        done = [r for r in rels if state["files"].pop(r, None) is not None]
        await _save(client, account, home, project, state)
        return {"accepted": done}


def _lines_text(text: str, lines: Any) -> Tuple[int, int, str]:
    try:
        a, b = int(lines.get("from")), int(lines.get("to"))
    except (AttributeError, TypeError, ValueError):
        raise PendingError(400, "“lines” is {from, to}, line numbers in the file now.")
    all_lines = text.split("\n")
    if a < 1 or b < a or a > max(1, len(all_lines)):
        raise PendingError(400, "Those lines are not in the file.")
    b = min(b, len(all_lines))
    return a, b, "\n".join(all_lines[a - 1:b])


async def deny(client, account: str, home: str, project: str, rel: str, *,
               reason: Any, lines: Any, removed: Any = "", agent_name: str = "") -> Dict[str, Any]:
    """A deny with a reason: recorded, and worded as the message the Code chat
    sends to the agent that wrote the lines. `lines` is one `{from, to}` or a
    list of them (every change in the file); `removed`, what the change took
    out, when it took lines out. Nothing in the file changes."""
    why = str(reason or "").strip()
    if not why:
        raise PendingError(400, "Say what's wrong with it, so the agent can fix it.")
    why = why[:REASON_MAX]
    now = await _read_text(client, account, posixpath.join(project, rel))
    if now is None:
        raise PendingError(415, "This file isn't text.")
    many = lines if isinstance(lines, list) else [lines]
    if not many or len(many) > 50:
        raise PendingError(400, "“lines” is {from, to}, or a list of up to 50 of them.")
    parts = [_lines_text(now, one) for one in many]
    gone = removed if isinstance(removed, str) else ""
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        f = state["files"].get(rel) or {}
        ask = {"id": uuid.uuid4().hex[:12], "path": rel, "from": parts[0][0], "to": parts[-1][1],
               "ranges": [[a, b] for a, b, _t in parts],
               "reason": why, "by": list(f.get("by") or []), "session": f.get("session", ""),
               "at": time.time()}
        state["asks"].append(ask)
        await _save(client, account, home, project, state)
    return {"ask": ask, "message": deny_message(rel, parts, why, agent_name, removed=gone[:LINES_MAX])}


def _fence(text: str) -> str:
    return "````" if "```" in text else "```"


def deny_message(rel: str, parts: List[Tuple[int, int, str]], why: str, agent_name: str = "",
                 *, removed: str = "") -> str:
    """What the person sends the agent for a denied change: the lines, the
    reason, and what to do. In the person's own voice; they pressed for it."""
    lead = f"{agent_name}: " if agent_name else ""
    def where(a: int, b: int) -> str:
        return f"line {a}" if a == b else f"lines {a}–{b}"
    if len(parts) == 1:
        a, b, _t = parts[0]
        head = f"{lead}I denied your change in {rel}, {where(a, b)}. What's wrong with it: {why}"
    else:
        head = (f"{lead}I denied your changes in {rel} ({', '.join(where(a, b) for a, b, _t in parts)}). "
                f"What's wrong with them: {why}")
    out = [head]
    budget = LINES_MAX
    for a, b, text in parts:
        text = text[:max(0, budget)]
        budget -= len(text)
        f = _fence(text)
        out.append(f"{rel}, {where(a, b)} now:\n{f}\n{text}\n{f}")
    if removed.strip():
        f = _fence(removed)
        out.append(f"What your change removed:\n{f}\n{removed}\n{f}")
    out.append("Revise those lines in place to fix that. Don't change anything else, "
               "and don't put the old lines back unless that is the fix.")
    return "\n\n".join(out)


async def add_mine(client, account: str, home: str, project: str, rel: str, *,
                   lines: Any, note: Any = "") -> Dict[str, Any]:
    """"I'll fix it myself": the lines go on the person's own list; the agent
    is told to leave them alone (`context_text`)."""
    now = await _read_text(client, account, posixpath.join(project, rel))
    if now is None:
        raise PendingError(415, "This file isn't text.")
    a, b, text = _lines_text(now, lines)
    if not text.strip():
        raise PendingError(400, "Those lines are empty; there is nothing to keep for you.")
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        row = {"id": uuid.uuid4().hex[:12], "path": rel, "from": a, "to": b,
               "text": text[:LINES_MAX], "note": str(note or "").strip()[:REASON_MAX],
               "at": time.time()}
        state["mine"].append(row)
        await _save(client, account, home, project, state)
    return {"mine": row}


async def clear_mine(client, account: str, home: str, project: str, ids: Iterable[str]) -> Dict[str, Any]:
    wanted = {str(i) for i in ids}
    async with _lock(account, project):
        state = await _load(client, account, home, project)
        before = len(state["mine"])
        state["mine"] = [r for r in state["mine"] if r.get("id") not in wanted]
        await _save(client, account, home, project, state)
        return {"cleared": before - len(state["mine"])}


# ── what the agent is told each turn (`code_rules.context_message`) ──────────

def context_text(state: Dict[str, Any]) -> str:
    """The person's own lines, which the agent leaves alone."""
    rows = state.get("mine") or []
    if not rows:
        return ""
    out = ["### Lines the person is fixing themselves\n",
           "The person took these lines to fix by hand. Do not change them, and "
           "do not reformat around them; work elsewhere in the file as asked.\n"]
    for r in rows[-40:]:
        where = f"{r.get('path')}, line {r.get('from')}" if r.get("from") == r.get("to") \
            else f"{r.get('path')}, lines {r.get('from')}–{r.get('to')}"
        first = str(r.get("text") or "").split("\n", 1)[0][:160]
        out.append(f"- {where}" + (f" (starting `{first}`)" if first.strip() else ""))
    return "\n".join(out) + "\n"


async def context_for(client, account: str, home: str, project: str) -> str:
    try:
        state = await _load(client, account, home, project)
    except Exception as e:  # noqa: BLE001 — the turn goes on without it
        logger.info("pending changes not read for a turn: %s", type(e).__name__)
        return ""
    return context_text(state)


def _reset_for_tests() -> None:
    _locks.clear()
    _loops.clear()


__all__ = [
    "PendingError", "STATE_FILE", "GENERATED_DIRS", "generated", "note_agent_writes", "listing", "set_base", "accept_all",
    "deny", "deny_message", "add_mine", "clear_mine", "context_text", "context_for",
]
