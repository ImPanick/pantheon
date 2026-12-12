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

**Across copies of Pantheon** (`B2569`). A hold is taken in the memory of the
copy whose chat runs, so on a deployment of several copies each one tells the
others (`src/bus.py`, topic `claims`): the files a chat took, and every
`ALIVE_EVERY` seconds which of its chats still run and hold something. A hold
another copy told of counts here while that copy keeps saying its chat runs,
and lapses `ALIVE_LAPSE` seconds after it last did (a copy that stopped). Two
chats on two copies taking one file in the same instant can both get it; the
window is the time a message takes between copies.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Dict, List, Optional, Set, Tuple

logger = logging.getLogger(__name__)

#: How many files one account's holds may name at once; the oldest lapsed
#: holds are let go first when it is reached.
MAX_HOLDS = 4096

_LOCK = threading.Lock()
#: (room, path) -> (session, when it was taken, the account that took it).
#: The room is the account, or a shared project's `project:<id>` (`B2565`).
_HOLDS: Dict[Tuple[str, str], Tuple[str, float, str]] = {}

#: `B2569`. Holds other copies told of: (room, path) -> (session, when heard,
#: account, copy, when taken by the wall clock).
_REMOTE: Dict[Tuple[str, str], Tuple[str, float, str, str, int]] = {}
#: Each other copy's running chats that hold something, and when it last said so.
_ALIVE: Dict[str, Tuple[Set[str], float]] = {}
#: How often a copy says which of its chats still run and hold a file.
ALIVE_EVERY = 15.0
#: How long after a copy last said so its holds still count here.
ALIVE_LAPSE = 45.0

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
            far = _REMOTE.get(key)
            if far and far[0] != session_id and _alive_elsewhere(far):
                out = {"path": key[1], "session": far[0]}
                if far[2] != account:
                    out["theirs"] = True
                return out
        _prune(account)
        for key in keys:
            _HOLDS[key] = (session_id, now, account)
            _REMOTE.pop(key, None)
    _tell({"take": [list(k) for k in keys], "session": session_id, "account": account,
           "since": int(now)})
    return None


# ── other copies (`B2569`) ──────────────────────────────────────────────────

def _alive_elsewhere(far: Tuple[str, float, str, str, int], now: Optional[float] = None) -> bool:
    """A hold another copy told of still counts: just taken, or its chat
    named running in that copy's latest word."""
    now = time.monotonic() if now is None else now
    session, at, _acct, origin, _since = far
    if now - at <= ALIVE_LAPSE:
        return True
    alive = _ALIVE.get(origin)
    return bool(alive and session in alive[0] and now - alive[1] <= ALIVE_LAPSE)


def _tell(body: Dict[str, Any]) -> None:
    try:
        from src import bus
        if bus.shared():
            bus.publish("claims", body)
    except Exception as e:  # noqa: BLE001 — a hold is still kept on this copy
        logger.info("a hold was not told to the other copies: %s", type(e).__name__)


def _heard(body: Dict[str, Any], origin: str) -> None:
    """What another copy said on `claims`."""
    now = time.monotonic()
    with _LOCK:
        if isinstance(body.get("take"), list):
            session, account = str(body.get("session") or ""), str(body.get("account") or "")
            try:
                since = int(body.get("since") or time.time())
            except (TypeError, ValueError):
                since = int(time.time())
            for k in body["take"]:
                if isinstance(k, list) and len(k) == 2 and session:
                    key = (str(k[0]), str(k[1]))
                    mine = _HOLDS.get(key)
                    if mine and mine[0] != session and _running(mine[0]):
                        continue   # this copy's running chat holds it: its claim stands here
                    _REMOTE[key] = (session, now, account, origin, since)
        if isinstance(body.get("alive"), list):
            alive = {str(x) for x in body["alive"]}
            _ALIVE[origin] = (alive, now)
            for key, far in list(_REMOTE.items()):
                if far[3] == origin and far[0] not in alive and now - far[1] > 1.0:
                    _REMOTE.pop(key, None)


def _running_here() -> List[str]:
    with _LOCK:
        sessions = {v[0] for v in _HOLDS.values()}
    return sorted(s for s in sessions if _running(s))


def tell_alive() -> None:
    """Say which of this copy's chats still run and hold a file; forget the
    holds of copies not heard from."""
    now = time.monotonic()
    with _LOCK:
        for origin, (_s, at) in list(_ALIVE.items()):
            if now - at > ALIVE_LAPSE * 4:
                _ALIVE.pop(origin, None)
        for key, far in list(_REMOTE.items()):
            if not _alive_elsewhere(far, now):
                _REMOTE.pop(key, None)
    _tell({"alive": _running_here()})


async def keep_telling() -> None:
    """While copies share a line: `tell_alive` every `ALIVE_EVERY` seconds."""
    from src import bus
    from src.jitter import sleep_jittered
    if not bus.shared():
        return
    while True:
        try:
            tell_alive()
        except Exception as e:  # noqa: BLE001 — the next round tells again
            logger.info("holds not told to the other copies: %s", type(e).__name__)
        await sleep_jittered(ALIVE_EVERY)


def held(account: str, rooms: Optional[List[str]] = None) -> List[Dict[str, Any]]:
    """The files the account's running chats hold, and every editor's in the
    shared projects `rooms` names: `{path, session, since, mine}`."""
    keys = {account, *(rooms or ())}
    with _LOCK:
        rows = [(k[1], v[0], v[1], v[2] == account) for k, v in _HOLDS.items() if k[0] in keys]
        far = [(k[1], v[0], v[4], v[2] == account) for k, v in _REMOTE.items()
               if k[0] in keys and k not in _HOLDS and _alive_elsewhere(v)]
    here = [{"path": p, "session": s, "since": int(t), "mine": m}
            for p, s, t, m in sorted(rows) if _running(s)]
    # `B2569`: a hold another copy told of.
    there = [{"path": p, "session": s, "since": t, "mine": m} for p, s, t, m in sorted(far)]
    return here + there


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
        _REMOTE.clear()
        _ALIVE.clear()


def _listen() -> None:
    from src import bus
    bus.on("claims", _heard)


_listen()

__all__ = ["take", "held", "patch_paths", "refusal", "tell_alive", "keep_telling",
           "MAX_HOLDS", "ALIVE_EVERY", "ALIVE_LAPSE"]
