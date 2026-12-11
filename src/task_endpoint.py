# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared resolver for background-task AI endpoints."""

import contextvars
from contextlib import contextmanager

from src.endpoint_resolver import (
    resolve_endpoint,
    resolve_utility_fallback_candidates,
)
from src.llm_core import llm_call_async_with_fallback
from src.interactive_gate import wait_for_interactive_quiet


def resolve_task_endpoint(fallback_url=None, fallback_model=None, fallback_headers=None, owner=None):
    """Return (endpoint_url, model, headers) for background tasks.

    Reads task_endpoint_id / task_model from admin settings.
    Falls back to the provided values when the setting is empty or the
    endpoint cannot be resolved.
    """
    return resolve_endpoint("task", fallback_url, fallback_model, fallback_headers, owner=owner)


def resolve_side_job_endpoint(fallback_url=None, fallback_model=None, fallback_headers=None, owner=None):
    """`B2136`. The model for a job a chat turn sets off beside its answer (the
    title, saved-memory and skill extraction): the Background Tasks model,
    else the Utility model, else the chat's own model. Whatever model each
    setting names; none is assumed (`D-2026-10-07-02` §1).

    It read the Background Tasks setting and then the chat's model, so a
    Utility model an admin set for exactly this light work was passed over and
    the chat's own model, on a local server the one holding the conversation's
    cache, did the job."""
    # `B2401`. A setting whose model the turn's route guard would refuse is
    # passed over, so a chat held to local models never sends its words to a
    # cloud model for its title or its memories.
    from src import route_locality
    for prefix in ("task", "utility"):
        url, model, headers = resolve_endpoint(prefix, owner=owner)
        if url and model and route_locality.allowed(url):
            return url, model, headers
    return fallback_url, fallback_model, fallback_headers


def _server(url):
    from urllib.parse import urlsplit
    try:
        u = urlsplit(str(url or ""))
        return (u.scheme.lower(), (u.netloc or "").lower())
    except Exception:
        return ("", "")


def _side_job_would_swap(side, own) -> bool:
    """`B2517`. Whether asking the side-job model would make the chat's own
    local model server put the chat's model away: both on that one server, the
    chat's model loaded there and the side-job model not. A side-job model on
    another server or in the cloud never does, and nor does one already
    loaded beside the chat's. Reads the server's list (`src/model_swap.plan`),
    so it runs in a worker thread."""
    if not (side[0] and side[1] and own[0] and own[1]):
        return False
    if _server(side[0]) != _server(own[0]):
        return False
    try:
        from src import model_swap
        from src.model_context import is_local_endpoint
        if not is_local_endpoint(own[0]):
            return False
        own_loaded = model_swap.plan(own[0], own[1]).get("action") == model_swap.ACTION_NONE
        side_loaded = model_swap.plan(side[0], side[1]).get("action") == model_swap.ACTION_NONE
        return own_loaded and not side_loaded
    except Exception:
        return False


def side_job_models(chat_url, chat_model, chat_headers=None, owner=None) -> list:
    """`B2517`. The models for a job a chat turn sets off (its title, tags,
    memory, skills, label memory), in the order to ask them: the side-job model
    (`resolve_side_job_endpoint`) and the chat's own model, the chat's own
    first when asking the side-job model would swap the chat's model out of a
    one-GPU server (`_side_job_would_swap`). Unloading the model the person is
    talking to for a few words of a side job made the next-step suggestion
    wait behind two loads and the person's next message behind one."""
    side = tuple(resolve_side_job_endpoint(chat_url, chat_model, chat_headers, owner=owner))
    own = (chat_url, chat_model, chat_headers)
    models = [m for m in (side, own) if m[0] and m[1]]
    if len(models) == 2 and (side[0], side[1]) == (own[0], own[1]):
        models = models[:1]
    if len(models) == 2 and _side_job_would_swap(side, own):
        models.reverse()
    return models


def side_job_endpoint_for_turn(chat_url, chat_model, chat_headers=None, owner=None):
    """`B2517`. The one model a turn's side job asks: the first of
    `side_job_models`, else the chat's own values as given."""
    models = side_job_models(chat_url, chat_model, chat_headers, owner=owner)
    return models[0] if models else (chat_url, chat_model, chat_headers)


#: `B2100`. The model a built-in task picked, for the length of its run. The
#: task form offers Model for every task and the list shows it, but the ten
#: model-backed actions resolved their model here, with no per-task choice, so
#: the Background Tasks model always won. `TaskScheduler._execute_action` sets
#: this (after `_usable_route` has checked the pick is still listed) and every
#: action's call reaches it through `resolve_task_candidates`, the one resolver
#: they already share. A contextvar rather than a parameter: ten actions and a
#: dozen call sites inherit it without a signature changing.
_TASK_MODEL_PIN = contextvars.ContextVar("pantheon_task_model_pin", default=None)


@contextmanager
def task_model_pinned(url, model, headers=None):
    """Run the body with `(url, model)` as the only background-task candidate."""
    token = _TASK_MODEL_PIN.set((url, model, dict(headers or {})))
    try:
        yield
    finally:
        _TASK_MODEL_PIN.reset(token)


def resolve_task_candidates(
    fallback_url=None,
    fallback_model=None,
    fallback_headers=None,
    owner=None,
):
    """Return ordered background-task LLM candidates.

    Order:
    1. configured Background Tasks endpoint/model, or caller fallback
    2. Utility endpoint/model
    3. Default endpoint/model
    4. Utility fallback chain

    Inside `task_model_pinned` (`B2100`) the pinned model is the only
    candidate: a task that picked a model runs on it or not at all, never on
    the default (`D-2026-10-07-02` §1).
    """
    pinned = _TASK_MODEL_PIN.get()
    if pinned is not None:
        return [pinned]
    candidates = []

    def _append(url, model, headers):
        if not url or not model:
            return
        key = (url, model)
        if any((u, m) == key for u, m, _ in candidates):
            return
        candidates.append((url, model, headers or {}))

    _append(*resolve_task_endpoint(fallback_url, fallback_model, fallback_headers, owner=owner))
    _append(*resolve_endpoint("utility", owner=owner))
    _append(*resolve_endpoint("default", owner=owner))
    for url, model, headers in resolve_utility_fallback_candidates(owner=owner):
        _append(url, model, headers)
    return candidates


async def task_llm_call_async(
    messages,
    *,
    fallback_url=None,
    fallback_model=None,
    fallback_headers=None,
    owner=None,
    **kwargs,
):
    """Call the shared background-task LLM candidate chain."""
    candidates = resolve_task_candidates(
        fallback_url=fallback_url,
        fallback_model=fallback_model,
        fallback_headers=fallback_headers,
        owner=owner,
    )
    if not candidates:
        raise RuntimeError("No LLM endpoint available for background task")
    await wait_for_interactive_quiet("background task LLM")
    kwargs.setdefault("workload", "background")
    return await llm_call_async_with_fallback(candidates, messages=messages, **kwargs)
