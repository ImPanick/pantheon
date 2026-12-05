# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P19 (`B2433`). Pantheon's own folders, which no person and no
agent opens, lists, reads or changes as a project.

The owner, 2026-12-05: *"Pantheon's system routing was displayed instead of
just the project"*, then *"someone can DEFINITELY fuck their own platform up if
Pantheon's system itself isnt 'ignored' from user file discovery in project
setups"*. So this is a guard, not a display filter: every path rule that
already refuses `.ssh` (`tool_execution._is_sensitive_path`) and the install's
records (`tool_execution._is_install_record`) asks this module too, which puts
it in front of the Code window's routes, the folder picker, workspace binding,
the live documents, the terminal's folder and every file tool an agent runs,
on the host and in the workstation.

Two kinds of place:

* **In a home** (the person's workstation home, or this machine's): the
  folders Pantheon keeps its own state in for that person: the Code window's
  checkpoints and pending changes (`~/.local/share/pantheon`), the repo map and
  shell reports (`~/.cache/pantheon`, `~/.cache/pantheon-run`), and anything
  named `.pantheon-…` (a test run's report, the workstation's accounts, the
  daemon's starting points). Matched on the path's own parts after `..` is
  folded, so a relative path, a `~`, or a path that climbs back in is caught,
  and the callers check the path the workstation resolved too, so a symlink
  that points in is caught as well. A project's own `.pantheon/` folder (this
  repository has one) is the person's and stays theirs.
* **On this machine**: Pantheon's install (its program: `core`, `routes`,
  `src`, `static`…) and the data directory's own stores. The data directory's
  content folders (`projects/`, `uploads/`, and the like) stay reachable, as
  `_is_install_record` always left them.

Pantheon reads and writes its own folders itself through the workstation
client and its own file calls, never through these rules, so nothing it keeps
there stops working.
"""

from __future__ import annotations

import os
import posixpath
from typing import Optional, Tuple

#: Folders in a home that hold Pantheon's own state, as runs of path parts.
HOME_DIRS: Tuple[Tuple[str, ...], ...] = (
    (".local", "share", "pantheon"),
    (".cache", "pantheon"),
    (".cache", "pantheon-run"),
)
#: A path part starting with this is one of Pantheon's own (`.pantheon-tests.x`,
#: `.pantheon-workstation`, `.pantheon-starting-points`). `.pantheon` alone is not.
HOME_PREFIX = ".pantheon-"

#: Stores in the data directory that Pantheon reads and writes itself, beyond
#: the records `_is_install_record` names: the vector stores, the embedding
#: model's cache, the background jobs' state and the reasoning cache.
DATA_STORES: Tuple[str, ...] = (
    "chroma", "vectors", "memory_vectors", "rag", "fastembed_cache",
    "bg_jobs", "reasoning_cache",
)

#: Said to the model and the person, so they know what it is and where to go.
REFUSAL = ("path '{path}' is one of Pantheon's own folders (its program, or the "
           "state it keeps for you), which no project, file tool or agent opens "
           "or changes. Work in a project folder instead: your projects folder "
           "holds them.")


def _parts(path: str) -> list:
    """The path's parts, case-folded, with `.` and `..` folded away, for either
    separator."""
    text = str(path or "").replace("\\", "/")
    norm = posixpath.normpath(text) if text else ""
    return [p.casefold() for p in norm.split("/") if p and p != "."]


def in_home_state(path: str) -> bool:
    """Whether `path` is in, or is, one of the folders a home keeps Pantheon's
    own state in (`HOME_DIRS`, `HOME_PREFIX`)."""
    parts = _parts(path)
    for part in parts:
        if part.startswith(HOME_PREFIX):
            return True
    for run in HOME_DIRS:
        n = len(run)
        for i in range(len(parts) - n + 1):
            if tuple(parts[i:i + n]) == run:
                return True
    return False


def _real(path: str) -> str:
    try:
        return os.path.normcase(os.path.realpath(path))
    except OSError:
        return os.path.normcase(os.path.abspath(path))


def _inside(target: str, folder: str) -> bool:
    try:
        return target == folder or os.path.commonpath([target, folder]) == folder
    except ValueError:
        return False


def install_root() -> str:
    from src.runtime_paths import get_app_root
    return _real(get_app_root())


def data_dir() -> str:
    from src.constants import DATA_DIR
    return _real(DATA_DIR)


def in_install(resolved: str) -> bool:
    """Whether a path on this machine is part of Pantheon itself: in its
    install but not in its data directory, or in one of the data directory's
    own stores (`DATA_STORES`). The install folder itself counts."""
    target = _real(resolved)
    data = data_dir()
    if _inside(target, data):
        return any(_inside(target, os.path.join(data, s)) for s in DATA_STORES)
    return _inside(target, install_root())


def holds_install(resolved: str) -> bool:
    """Whether a folder has Pantheon's install inside it (`/app` in the image,
    the folder a source checkout runs from). Bound as a project it would show
    Pantheon's program as part of the project."""
    target = _real(resolved)
    root = install_root()
    return target != root and _inside(root, target) and not _inside(target, data_dir())


def project_refusal(resolved: str) -> Optional[str]:
    """Why a folder on this machine is not a project, or None: it is part of
    Pantheon, holds Pantheon's install, is the data directory itself, or is in
    the data directory outside the projects folder."""
    target = _real(resolved)
    if in_install(target) or holds_install(target) or in_home_state(target):
        return "Pantheon's own folders are not a project."
    data = data_dir()
    if _inside(target, data):
        from src.tool_execution import projects_base
        if not _inside(target, _real(projects_base(create=False))):
            return "Only folders in your projects folder are projects here."
    return None
