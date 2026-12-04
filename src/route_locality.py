# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2401`. Where a model call sends a person's words, and the one guard that
holds a turn to local models.

**One answer to "does this leave the house".** `locality(url)` is ``"local"``
for a model server on this machine, the Docker host, a private address or the
tailnet, or an endpoint an admin marked Local; anything else, and anything it
cannot read, is ``"cloud"``. It is `model_context.is_local_endpoint`, the
strictest of the classifiers the repo already had, and it fails closed: an
unknown host is treated as one that keeps what it is sent. Apollo's budget
(`src/apollo/budget.billed`) asks it. Cost tracking (`endpoint_resolver.
endpoint_cost_tracked`) and the reachability probe (`model_routes.
_classify_endpoint`) ask other questions — "is this billed", "may this be
probed" — and their answers are pinned host by host in
`tests/test_one_list_of_local_names.py`, so they keep them.

**One guard for the turn.** A turn that must keep to local models (a chat in
an Apollo space pinned local today, a labeled chat later) runs inside
`guard_scope(RouteGuard(...))`. Every way a turn reaches a model asks it:

* the three `llm_core` entry points (`llm_call`, `llm_call_async`,
  `stream_llm`), so a fallback or a side job that got past the lists below
  is still refused at the door;
* picture generation and editing (`src/ai_interaction.py`) and embeddings
  (`src/embeddings.py`), which do not go through `llm_core`;
* the fallback list (`src/foreground_model_routing.py`) and the side-job
  resolver (`src/task_endpoint.resolve_side_job_endpoint`), which drop what
  the guard would refuse, so a fallback is never tried only to be refused.

The guard travels with the turn's context: a task or a worker thread started
inside inherits it, as the turn policy (`src/nobody_mode.py`) does.
"""
from __future__ import annotations

import asyncio
import contextvars
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterator, Optional

LOCAL = "local"
CLOUD = "cloud"


def locality(url: Optional[str]) -> str:
    """``"local"`` or ``"cloud"`` for an endpoint address. No address, or one
    that cannot be read, is ``"cloud"``: the cautious side."""
    text = str(url or "").strip()
    if not text:
        return CLOUD
    try:
        from src.model_context import is_local_endpoint
        return LOCAL if is_local_endpoint(text) else CLOUD
    except Exception:  # noqa: BLE001 — unknown is treated as leaving
        return CLOUD


@dataclass(frozen=True)
class RouteGuard:
    """What a turn is held to. ``local_only`` refuses every cloud endpoint;
    ``sentence`` is what the person reads when a call is refused, naming why
    (the space, later the label)."""

    local_only: bool = True
    sentence: str = "This chat keeps to local models, so nothing in it leaves this server."

    def stricter(self, other: Optional["RouteGuard"]) -> "RouteGuard":
        if other is None:
            return self
        if other.local_only and not self.local_only:
            return other
        return self


class RouteRefused(RuntimeError):
    """A model call the turn's guard refused before anything was sent."""

    status = 409

    def __init__(self, sentence: str):
        super().__init__(sentence)
        self.sentence = sentence


_guard: contextvars.ContextVar[Optional[RouteGuard]] = contextvars.ContextVar(
    "pantheon_route_guard", default=None
)


def current_guard() -> Optional[RouteGuard]:
    return _guard.get()


@contextmanager
def guard_scope(guard: Optional[RouteGuard]) -> Iterator[None]:
    """Run the work inside held to *guard*, made stricter than any guard it is
    already under (``None`` adds nothing)."""
    held = current_guard()
    wanted = guard.stricter(held) if guard is not None else held
    token = _guard.set(wanted)
    try:
        yield
    finally:
        try:
            _guard.reset(token)
        except ValueError:
            # Ended in another context (a streamed reply's generator closed
            # elsewhere); that context's copy goes with it.
            pass


def refusal(url: Optional[str]) -> Optional[str]:
    """The sentence a call to *url* is refused with under the current guard,
    or ``None`` when it may go."""
    guard = current_guard()
    if guard is None or not guard.local_only:
        return None
    return guard.sentence if locality(url) == CLOUD else None


def allowed(url: Optional[str]) -> bool:
    return refusal(url) is None


def check_route(url: Optional[str]) -> None:
    """Raise `RouteRefused` when the current guard refuses *url*."""
    sentence = refusal(url)
    if sentence:
        raise RouteRefused(sentence)


async def check_route_async(url: Optional[str]) -> None:
    """`check_route` for the async doors to a model. Telling a local endpoint
    from a cloud one can read the configured endpoints from the database, so
    that read runs on a worker thread (with this context's guard), never on
    the event loop. With no guard, or one that allows the cloud, nothing is
    read at all."""
    guard = current_guard()
    if guard is None or not guard.local_only:
        return
    sentence = await asyncio.to_thread(refusal, url)
    if sentence:
        raise RouteRefused(sentence)
