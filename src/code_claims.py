# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which chat is changing which file, while several run at once (`code-ide`
P24, `B2438`).

Panick (2026-12-06): "multiple-chats to multiple-actions in parallel in the
IDE". Two of a person's chats can now run in one project at the same time,
and two agents writing one file at once lose each other's work: each reads
the file, changes its copy and writes it back over the other's.

So the first chat whose run writes a file holds it for as long as that run
goes on, and a write to it from another chat's run is refused with a sentence
the model can act on: work on other files, or read it again once that chat's
run has ended. A hold lapses by itself when its run ends (`agent_runs`), so
there is nothing to release and nothing left behind by a crash or a restart;
a chat holds what it wrote until it stops, never longer.

Only chats with a run of their own in `agent_runs` (the chats a person types
in, the Code window's included) take or are held to a hold. A child the chat
handed work to runs in the fleet and writes as its parent's helper: it is
neither held off its parent's files nor holds them (a known limit, said in
the tracker row).

Keyed by the workstation account and the file's full path, so two people, or
one person's two projects, never meet here — except in a Code project shared
with people (`B2565`, `src/code_projects.py`), which is keyed by the project:
there one person's running chat holds a file against every editor's chats,
and the refusal says it is someone else's.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

#: How many files one account's holds may name at once; the oldest lapsed
#: holds are let go first when it is reached.
MAX_HOLDS = 4096

_LOCK = threading.Lock()
#: (room, path) -> (session, when it was taken, the account that took it).
#: The room is the account, or a shared project's `project:<id>` (`B2565`).
_HOLDS: Dict[Tuple[str, str], Tuple[str, float, str]] = {}

_PATCH_FILE = re.compile(r"^\*\*\* (?:Add|Delete|Update) File: (.+?)\s*$", re.M)


def _running(session_id: str) -> bool:
    from src import agent_runs
    try:
        return agent_runs.is_active(session_id)
    except Exception:  # noqa: BLE001 — a registry that can't answer holds nothing
        return False


def _prune(account: str) -> None:
    mine = [k for k, v in _HOLDS.items() if v[2] == account]
    if len(mine) < MAX_HOLDS:
        return
    for key in mine:
        if not _running(_HOLDS[key][0]):
            _HOLDS.pop(key, None)


def _room(account: str, path: str) -> str:
    try:
        from src.code_projects import room_of
        return room_of(path) or account
    except Exception:  # noqa: BLE001 — a database that can't say keeps the account's own key
        return account


def take(account: str, paths: List[str], session_id: Optional[str]) -> Optional[Dict[str, Any]]:
    """Hold `paths` for `session_id`'s run, all of them or none. Returns None
    when the write may go ahead, or `{path, session}` for the first file
    another chat's running run holds, with `theirs` when that chat is another
    person's, in a shared project. A writer with no run of its own neither
    takes nor is refused a hold."""
    if not account or not session_id or not paths or not _running(session_id):
        return None
    now = time.time()
    keys = [(_room(account, path), path) for path in paths]
    with _LOCK:
        for key in keys:
            held = _HOLDS.get(key)
            if held and held[0] != session_id and _running(held[0]):
                out = {"path": key[1], "session": held[0]}
                if held[2] != account:
                    out["theirs"] = True   # another person's chat, in a shared project
                return out
        _prune(account)
        for key in keys:
            _HOLDS[key] = (session_id, now, account)
    return None


def held(account: str, rooms: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """The files the account's running chats hold, and every editor's in the
    shared projects `rooms` names: `{path, session, since, mine}`."""
    keys = {account, *(rooms or ())}
    with _LOCK:
        rows = [(k[1], v[0], v[1], v[2] == account) for k, v in _HOLDS.items() if k[0] in keys]
    return [{"path": p, "session": s, "since": int(t), "mine": m}
            for p, s, t, m in sorted(rows) if _running(s)]


def patch_paths(patch_text: str) -> List[str]:
    """The files an `apply_patch` patch names, in order, once each."""
    out: List[str] = []
    for m in _PATCH_FILE.finditer(str(patch_text or "")):
        p = m.group(1).strip()
        if p and p not in out:
            out.append(p)
    return out


def refusal(tool: str, path: str, theirs: bool = False) -> Dict[str, Any]:
    """The tool's answer when another chat holds the file; `theirs` when that
    chat is another person's in a shared project (`B2565`)."""
    whose = ("a chat of another person who edits this shared project" if theirs
             else "another of your chats in this project")
    return {
        "error": (f"{tool}: {path} is being changed by {whose}, "
                  "which is still running. Nothing was written. Leave that file to it: carry on "
                  "with other files, or read this one again after that chat's run has ended and "
                  "change it then."),
        "exit_code": 1,
    }


def _reset() -> None:
    """Tests only."""
    with _LOCK:
        _HOLDS.clear()


__all__ = ["take", "held", "patch_paths", "refusal", "MAX_HOLDS"]
