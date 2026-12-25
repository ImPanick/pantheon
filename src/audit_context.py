# SPDX-License-Identifier: AGPL-3.0-or-later
"""Who is acting, for whatever records it (`B2745`, `B2746`).

A settings save, an admin gate and an audit writer are each a long way from
the request that caused them, so the request path (`src/audit_middleware.py`)
puts one `Acting` in a context variable and they read it there. Context
variables follow a request into the thread its handler runs in and into the
tasks it starts, and never into another request. The object is shared, not
copied, so a gate or a writer can leave a mark on it that the request path
reads when the handler is done:

  * an admin gate marks that it was asked, and whether it let the caller by;
  * an audit writer marks that the handler recorded its own row.

Nothing set means no request: a scheduled job, a script, the start of the
app. That is `system`.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import logging
from contextlib import contextmanager
from typing import Any, Callable, Iterator, List, Optional, Set

logger = logging.getLogger(__name__)

BROWSER, TOKEN, ASSISTANT, SYSTEM = "browser", "token", "assistant", "system"


class Acting:
    """One request, or one admin tool the assistant is running."""

    __slots__ = ("actor", "via", "token_id", "ip", "request_id",
                 "gate", "gate_passed", "recorded", "pending", "asking", "about", "over")

    def __init__(self, actor: Optional[str] = None, via: str = SYSTEM, *,
                 token_id: Optional[str] = None, ip: Optional[str] = None,
                 request_id: Optional[str] = None):
        self.actor = actor
        self.via = via
        self.token_id = token_id
        self.ip = ip
        self.request_id = request_id
        self.gate: Optional[str] = None
        self.gate_passed = False
        self.recorded = False
        self.pending: List[Any] = []
        self.asking = 0
        self.about: List[str] = []
        self.over = False


current: "contextvars.ContextVar[Optional[Acting]]" = contextvars.ContextVar(
    "pantheon_acting", default=None)


def now() -> Optional[Acting]:
    """Who is acting, or None for Pantheon itself. A loop or a job that a
    request happened to start carries that request with it for good; once the
    request is over, what it does is not that person's doing."""
    who = current.get()
    return None if who is None or who.over else who


def client_ip() -> Optional[str]:
    who = now()
    return who.ip if who is not None else None


def mark_recorded() -> None:
    who = current.get()
    if who is not None:
        who.recorded = True


def about(**facts: Any) -> None:
    """What a new thing's row should name: a route that makes one has no id in
    its path (`about(token_id=…, scopes=…)`). Ids and choices, never a secret
    and never what a person typed at length."""
    who = current.get()
    if who is not None:
        who.about += [f"{k}={str(v)[:80]}" for k, v in facts.items() if v not in (None, "")]


def note_gate(gate: str, passed: bool) -> None:
    """An admin gate was asked about this request. One that let it by counts,
    whatever a later question about more privilege answers."""
    who = current.get()
    if who is None or who.asking:
        return
    if passed or not who.gate_passed:
        who.gate = gate
        who.gate_passed = who.gate_passed or passed


@contextmanager
def only_asking() -> Iterator[None]:
    """For a gate asked as a question (`middleware.runs_instance`): what it
    answers decides what a page shows, not whether the request may go on."""
    who = current.get()
    if who is None:
        yield
        return
    who.asking += 1
    try:
        yield
    finally:
        who.asking -= 1


@contextmanager
def acting(actor: Optional[str], via: str) -> Iterator[Acting]:
    """Run a block as `actor` through `via`: an admin tool of the assistant's,
    whose person may be long gone from the request that started the turn."""
    who = Acting(actor, via)
    token = current.set(who)
    try:
        yield who
    finally:
        current.reset(token)


_running: Set[Any] = set()


def off_loop(fn: Callable[..., Any], *args: Any, **kw: Any) -> None:
    """Run a database write now, or in a worker thread when called on the
    event loop (`B1580`: a write waiting on a held lock there is a wait for
    every request). The request it belongs to waits for it before it ends."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        fn(*args, **kw)
        return
    ctx = contextvars.copy_context()
    fut = loop.run_in_executor(None, functools.partial(ctx.run, fn, *args, **kw))
    _running.add(fut)
    fut.add_done_callback(_running.discard)
    who = current.get()
    if who is not None:
        who.pending.append(fut)
