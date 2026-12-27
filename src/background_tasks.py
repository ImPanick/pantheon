# SPDX-License-Identifier: AGPL-3.0-or-later
"""Fire-and-forget tasks that are not collected mid-run.

asyncio keeps only weak references to tasks made with `create_task`, so without
a strong one the garbage collector can collect a task while it runs and the
work silently never finishes. `spawn_tracked` holds the task in
`BACKGROUND_TASKS` until it is done, and says so when it fails: nobody awaits
such a task, so its exception was otherwise reported only when it was collected,
if at all.

`B2175`. `routes/chat_helpers.py` (extraction, auto-naming) and
`src/builtin_mcp.py` (server registration at start-up) each had a same-bodied
`_spawn_bg` with its own set; both use this one now, under their old names.
"""
from __future__ import annotations

import asyncio
import logging
import weakref
from typing import Coroutine, Iterable, List, Optional

logger = logging.getLogger(__name__)

BACKGROUND_TASKS: set[asyncio.Task] = set()
#: Whose a task is, where it writes under somebody's name.
_WHOSE: "weakref.WeakKeyDictionary[asyncio.Task, str]" = weakref.WeakKeyDictionary()


def _done(task: asyncio.Task) -> None:
    BACKGROUND_TASKS.discard(task)
    if not task.cancelled() and task.exception() is not None:
        logger.error("Background work failed: %s", getattr(task.get_coro(), "__qualname__", "?"),
                     exc_info=task.exception())


def spawn_tracked(coro: Coroutine, *, owner: Optional[str] = None) -> asyncio.Task:
    """Schedule a background task and hold a strong reference until it finishes.
    One that writes under *owner*'s name ends with their account (`cancel_for`)."""
    task = asyncio.create_task(coro)
    if owner:
        _WHOSE[task] = owner.lower()
    BACKGROUND_TASKS.add(task)
    task.add_done_callback(_done)
    return task


def cancel_for(owners: Iterable[str]) -> List[asyncio.Task]:
    """Cancel the unfinished tasks of these people; answers the ones cancelled."""
    names = set(owners)
    ending = [t for t in list(BACKGROUND_TASKS) if not t.done() and _WHOSE.get(t) in names]
    for task in ending:
        task.cancel()
    return ending
