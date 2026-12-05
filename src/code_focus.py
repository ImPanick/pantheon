# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P19 (`B2433`). The project an agent is working in, so the Code
window can follow it.

The owner, 2026-12-05, after watching an Apollo goal build a site while the
Code window sat on another project: *"when an agent is in-work it should auto
populate in the IDE (if not already, when another project is already in view,
and the agent starts whole new separate project,... the user should be given a
notice in the IDE 'Would you like to switch to the new Project {project
name}')"*.

Every tool an agent runs in the person's workstation goes through
`workstation_tools.run_in_workstation`, which knows the folder the tool was
pointed at, the files it wrote and, for a shell, the folder it ended in. From
those this module names the project (the folder the tool was pointed at, or
the first folder under the person's projects folder that a path falls in) and
keeps the latest one per person. The Code window asks for it
(`GET /api/code/focus`): with no project open it opens that one, and with
another open it offers to switch.

Kept in this process's memory, per person, like the live documents
(`src/code_live.py`): it says what is happening now, and a restart forgets
nothing that matters. One person's record is never another's, since it is
keyed on the owner the tool ran for.
"""

from __future__ import annotations

import itertools
import posixpath
import threading
import time
from typing import Any, Dict, Iterable, Optional

#: How long a project an agent worked in still counts as "being worked in".
FRESH_S = 600
#: The most people the map holds before it forgets the oldest.
OWNERS_MAX = 4096

_lock = threading.Lock()
_seq = itertools.count(1)
_latest: Dict[str, Dict[str, Any]] = {}


def _within(path: str, folder: str) -> bool:
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def project_of(*, workspace: Optional[str], home: str, roots: Iterable[str],
               paths: Iterable[str]) -> Optional[str]:
    """The project folder a tool call worked in, or None.

    `workspace` is the folder the tool was pointed at: it is the project
    itself unless it is the home or one of `roots` (the person's projects
    folders), which hold projects rather than being one. Otherwise the first of
    `paths` (files written, the folder a shell ended in) that falls inside a
    root names the project as the root's child it is under. A path straight in
    the home, or a dot folder, names none."""
    roots = [r.rstrip("/") for r in roots if r and r.startswith("/")]
    home = (home or "").rstrip("/")
    ws = (workspace or "").rstrip("/")
    if ws and ws.startswith("/") and ws != home and ws not in roots:
        return ws
    for raw in paths:
        p = str(raw or "").rstrip("/")
        if not p.startswith("/"):
            continue
        for root in roots:
            if p != root and _within(p, root):
                first = p[len(root) + 1:].split("/", 1)[0]
                if first and not first.startswith("."):
                    return posixpath.join(root, first)
    return None


def note(owner: Optional[str], project: Optional[str], *, agent: Optional[str] = None,
         name: str = "", path: str = "", now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """Record that `agent` (named `name`) is working in `project` for `owner`.
    `path` is the file it touched, relative to the project, when there is
    one. Returns the record, or None when there is nothing to record."""
    if not owner or not project or not project.startswith("/"):
        return None
    t = time.time() if now is None else now
    rel = path[len(project) + 1:] if path and _within(path, project) and path != project else ""
    rec = {
        "seq": next(_seq),
        "project": project,
        "name": posixpath.basename(project.rstrip("/")) or project,
        "agent": str(agent or "")[:120],
        "agent_name": (name or "The agent")[:120],
        "path": rel[:1024],
        "at": t,
    }
    with _lock:
        if len(_latest) >= OWNERS_MAX and owner not in _latest:
            oldest = min(_latest, key=lambda k: _latest[k]["at"])
            _latest.pop(oldest, None)
        _latest[owner] = rec
    return rec


def latest(owner: Optional[str], *, since: int = 0, now: Optional[float] = None) -> Optional[Dict[str, Any]]:
    """The person's latest record if it is newer than `since` and still
    fresh, else None."""
    if not owner:
        return None
    t = time.time() if now is None else now
    with _lock:
        rec = _latest.get(owner)
    if rec is None or rec["seq"] <= since or t - rec["at"] > FRESH_S:
        return None
    return dict(rec)


def _reset_for_tests() -> None:
    with _lock:
        _latest.clear()
