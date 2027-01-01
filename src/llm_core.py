# SPDX-License-Identifier: AGPL-3.0-or-later
# src/llm_core.py
import contextvars
import httpx
import asyncio
import copy
import time
import json
import logging
import hashlib
import threading
import collections
import re
import os
import math
from contextlib import asynccontextmanager, contextmanager
from fastapi import HTTPException
from typing import Optional, Dict, List, Tuple
from src.model_context import get_context_length, DEFAULT_CONTEXT, is_local_endpoint
from src.prompt_security import (
    is_framed_context_content,
    is_untrusted_context_content,
)
from src.constants import PANTHEON_USER_AGENT
from src.rate_limiter import outbound as _outbound
from src.rate_limiter import parse_retry_after as _retry_after
from src.rate_limiter import parse_reset_header as _reset_after
from src import reasoning_effort as _reasoning_effort
from src import openai_responses as _openai_responses
from src import prompt_cache as _prompt_cache
from src import route_locality as _route_locality   # `B2401`
from src import model_settings as _model_settings   # `B2476`
from src import model_request_rules as _request_rules   # `B2941`
from src.local_hosts import LOCAL_SERVER_NAMES

# Longest server-requested wait we will sit through inside a retry loop. Beyond
# this, honouring the header by sleeping would hold a user's request open for
# minutes; the right move is to stop retrying and let the caller fall back to
# another provider. Either way we have *read* the header, which is the part that
# was missing — nothing in this codebase looked at Retry-After before 2026-08-31.
_RETRY_AFTER_MAX_WAIT = 10.0
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

_LOCAL_MODEL_LOCK = asyncio.Lock()
_LOCAL_MODEL_WAITING_FOREGROUND = 0
_LOCAL_MODEL_CURRENT: Dict[str, object] = {}


def _normalize_usage_counts(input_value=0, output_value=0, cache_read=0, cache_write=0):
    """Return safe integer token counts, or ``None`` for malformed usage."""

    def _count(value):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if isinstance(value, int):
            count = value
        else:
            if not math.isfinite(value) or not value.is_integer():
                return None
            count = int(value)
        if count < 0 or count > (2**63 - 1):
            return None
        return count

    input_tokens = _count(input_value)
    output_tokens = _count(output_value)
    if input_tokens is None or output_tokens is None:
        return None
    usage = {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
    }
    # `P4-22`. Prompt-cache read/write, when the provider reports them. They
    # were pulled out of the Anthropic stream, written to a `logger.info` and
    # dropped — and the row's own words for why that matters are that cache hit
    # ratio is "the single biggest lever on real cost". A cached input token is
    # roughly a tenth the price of a fresh one, so a run whose prefix stopped
    # being cacheable gets an order of magnitude more expensive **with no
    # visible change at all**.
    #
    # Only when non-zero, and only the counts: a provider that does not report
    # them says nothing rather than reporting a ratio of nothing. Same rule as
    # every other field added in this phase — absence means "not reported", not
    # "zero".
    for key, value in (("cache_read_input_tokens", cache_read),
                       ("cache_creation_input_tokens", cache_write)):
        count = _count(value)
        if count:
            usage[key] = count
    return usage


def _normalize_http_status(value) -> Optional[int]:
    """Accept only genuine three-digit integral HTTP status values."""

    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        status = value
    elif isinstance(value, float):
        if not math.isfinite(value) or not value.is_integer():
            return None
        status = int(value)
    elif isinstance(value, str):
        text = value.strip()
        if not re.fullmatch(r"\d{3}", text):
            return None
        status = int(text)
    else:
        return None
    return status if 100 <= status <= 599 else None


def _local_model_gate_enabled() -> bool:
    from src.env_flags import env_flag
    return env_flag("PANTHEON_LOCAL_MODEL_GATE", True)


#: `B2136`. The workload a call is made as when its caller names none: set to
#: "background" around a turn's after-the-reply jobs (`background_workload`),
#: so every model call inside one queues behind the person's own and gives way
#: to it, without each call site passing it.
_DEFAULT_WORKLOAD: "contextvars.ContextVar[str]" = contextvars.ContextVar(
    "pantheon_default_workload", default="foreground")


@contextmanager
def background_workload():
    """`B2136`. Model calls made inside run as background work."""
    token = _DEFAULT_WORKLOAD.set("background")
    try:
        yield
    finally:
        _DEFAULT_WORKLOAD.reset(token)


def _gate_workload(workload: Optional[str]) -> str:
    if workload is None:
        workload = _DEFAULT_WORKLOAD.get()
    return "background" if str(workload or "").lower() == "background" else "foreground"


@asynccontextmanager
async def _local_model_slot(target_url: str, model: str, workload: Optional[str] = None):
    """Serialize local model traffic, with foreground chat taking priority.

    Most local servers expose one GPU/CPU generation pipe even when their HTTP
    API accepts multiple requests. Letting scheduled email/tasks and foreground
    chat hit that pipe together creates the user-visible "streams crossed" and
    "prompt waited behind a task" failure mode. Cloud providers are left alone.
    """
    # `B1588`. Whether the endpoint is local is a read of the endpoint table,
    # and every model call enters this gate on the event loop — so it is asked
    # on a worker thread.
    if not _local_model_gate_enabled() or not await asyncio.to_thread(is_local_endpoint, target_url):
        yield
        return

    global _LOCAL_MODEL_WAITING_FOREGROUND
    kind = _gate_workload(workload)
    current_task = asyncio.current_task()
    if kind == "foreground":
        _LOCAL_MODEL_WAITING_FOREGROUND += 1
        current = dict(_LOCAL_MODEL_CURRENT)
        if current.get("workload") == "background":
            task = current.get("task")
            if isinstance(task, asyncio.Task) and not task.done():
                logger.info(
                    "[model-gate] cancelling background local model call for foreground request model=%s",
                    model,
                )
                task.cancel()
    else:
        # Background work should not jump in while the browser/chat is active
        # or while a foreground request is waiting to acquire the local model.
        try:
            from src.interactive_gate import has_foreground_activity
        except Exception:
            has_foreground_activity = lambda: False  # type: ignore
        while _LOCAL_MODEL_WAITING_FOREGROUND > 0 or has_foreground_activity():
            await asyncio.sleep(0.25)

    acquired = False
    try:
        await _LOCAL_MODEL_LOCK.acquire()
        acquired = True
        if kind == "foreground":
            _LOCAL_MODEL_WAITING_FOREGROUND = max(0, _LOCAL_MODEL_WAITING_FOREGROUND - 1)
        _LOCAL_MODEL_CURRENT.clear()
        _LOCAL_MODEL_CURRENT.update({
            "task": current_task,
            "workload": kind,
            "url": target_url,
            "model": model,
            "started": time.time(),
        })
        await _make_room(target_url, model)
        yield
    finally:
        # `B2024`. A call that got the lock came off the count then; only one
        # that never got it (cancelled or failed while waiting) comes off
        # here. Taking it off twice made the count miss a request still
        # waiting, and let background work queue ahead of it.
        if kind == "foreground" and not acquired:
            _LOCAL_MODEL_WAITING_FOREGROUND = max(0, _LOCAL_MODEL_WAITING_FOREGROUND - 1)
        if acquired and _LOCAL_MODEL_LOCK.locked():
            owner = _LOCAL_MODEL_CURRENT.get("task")
            if owner is current_task:
                _LOCAL_MODEL_CURRENT.clear()
            _LOCAL_MODEL_LOCK.release()

class LLMConfig:
    """Configuration constants for LLM operations."""
    DEFAULT_TIMEOUT = 30
    DEFAULT_TEMPERATURE = 1.0
    DEFAULT_MAX_TOKENS = 0
    MAX_RETRIES = 3
    RETRY_DELAY = 0.5
    STREAM_TIMEOUT = 300
    # TCP+TLS connect budget for a SINGLE attempt. The old hard-coded 3.0s
    # assumed LAN/Tailscale peers ('SYN in <100ms'); it is too tight for public
    # cloud endpoints (offshore APIs take ~0.5-1.5s cold, with jitter), so a
    # brief blip on the first connect of an idle chat surfaced as a 503 on the
    # streaming path (which, unlike llm_call, does not retry the connect). A
    # genuinely dead upstream stays bounded by the dead-host cooldown. Override
    # with env LLM_CONNECT_TIMEOUT (seconds).
    CONNECT_TIMEOUT = float(os.getenv('LLM_CONNECT_TIMEOUT', '10') or '10')


class _FallbackIneligibleHTTPException(HTTPException):
    """HTTP-shaped provider failure that must never advance a route chain."""

    fallback_eligible = False


def _call_timeout(read_timeout) -> httpx.Timeout:
    """Per-request timeout for non-streaming LLM calls (connect from config)."""
    return httpx.Timeout(connect=LLMConfig.CONNECT_TIMEOUT, read=float(read_timeout), write=10.0, pool=5.0)


def _stream_timeout(read_timeout) -> httpx.Timeout:
    """Per-request timeout for streaming LLM calls (connect from config)."""
    return httpx.Timeout(connect=LLMConfig.CONNECT_TIMEOUT, read=float(read_timeout), write=30.0, pool=5.0)


# Cache for LLM responses
def _cache_header_identity(headers) -> str:
    """Return a non-secret identity for credential-distinct request routes."""

    if isinstance(headers, str):
        try:
            headers = json.loads(headers)
        except (TypeError, ValueError, json.JSONDecodeError):
            headers = {"_raw": headers}
    if not isinstance(headers, dict):
        headers = {}
    canonical = [
        (str(key).strip().lower(), str(value))
        for key, value in headers.items()
    ]
    canonical.sort()
    encoded = json.dumps(canonical, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def _get_cache_key(url: str, model: str, messages: List[Dict],
                   temperature: float, max_tokens: int, headers=None,
                   explicit_params=frozenset(), sampling=None) -> str:
    """Generate a cache key partitioned by endpoint and credential identity."""
    hashable_messages = []
    for msg in messages:
        sorted_items = tuple(sorted(msg.items()))
        hashable_messages.append(sorted_items)

    key = {
        'url': url,
        'model': model,
        'messages': hashable_messages,
        'temp': temperature,
        'max_tokens': max_tokens,
        # Never put credentials in a cache key or loggable cache payload.  The
        # digest only prevents responses from one configured account/route
        # being returned under another route with the same URL and model.
        'header_identity': _cache_header_identity(headers),
    }
    # `P2-13`. A temperature a person chose and the same number defaulted can
    # reach a local MiniMax endpoint as two different payloads — the default is
    # clamped, the choice is not — so they may not share an answer. Added only
    # when non-empty, so every key a caller without a choice computes is the
    # key it computed before.
    if explicit_params:
        key['explicit'] = sorted(explicit_params)
    # `B2476`. A model's own settings change the answer, so two settings may
    # not share one. Added only when the model has some, as `explicit` above.
    if sampling:
        key['sampling'] = sorted(sampling.items())
    content = json.dumps(key, sort_keys=True)
    return hashlib.sha256(content.encode()).hexdigest()

_response_cache = {}
_response_model_cache = {}

# Dead-host cooldown: maps host (scheme://host:port) -> unix ts when cooldown expires.
# When a connect to a host fails, we mark it dead for DEAD_HOST_COOLDOWN seconds so
# subsequent calls fail instantly instead of waiting on the connect timeout. Keeps
# one unreachable upstream from jamming chat across the rest of the app.
#
# But a SINGLE transient blip (local model briefly busy, a momentary
# Tailscale hiccup) used to trip a full 60s lockout — the user saw a
# 503 and thought the model died when it was fine a second later. So:
#   - require FAIL_THRESHOLD consecutive failures before cooling
#   - shorter cooldown so recovery is quick
#   - any success resets the failure counter immediately
DEAD_HOST_COOLDOWN = 20.0
_HOST_FAIL_THRESHOLD = 2
_dead_hosts: Dict[str, float] = {}
_host_fails: Dict[str, int] = {}
# Guards the two maps above. The synchronous llm_call() runs inside FastAPI's
# threadpool (sync routes such as /sessions/auto-sort) while llm_call_async()
# runs on the event loop, so these maps are mutated from multiple OS threads.
# Without the lock the get()+1+set on _host_fails is a read-modify-write that
# loses failure counts under concurrent connect errors (issue #659).
_host_health_lock = threading.Lock()
_model_activity: Dict[str, float] = {}

_HARMONY_MARKER_RE = re.compile(
    r"<\|channel\|>(analysis|commentary|final)"
    r"|<\|start\|>(?:assistant|system|user|tool)?"
    r"|<\|message\|>"
    r"|<\|end\|>"
    r"|<\|return\|>"
    r"|<\|call\|>"
)
_HARMONY_MARKERS = (
    "<|channel|>analysis",
    "<|channel|>commentary",
    "<|channel|>final",
    "<|start|>assistant",
    "<|start|>system",
    "<|start|>user",
    "<|start|>tool",
    "<|start|>",
    "<|message|>",
    "<|end|>",
    "<|return|>",
    "<|call|>",
)
_HARMONY_MAX_MARKER_LEN = max(len(marker) for marker in _HARMONY_MARKERS)

_VISIBLE_CHAT_TEMPLATE_ARTIFACT_RE = re.compile(
    r"(?:\|end\|)+\|?assistan(?:t)?\|?"
    r"|\|assistan(?:t)?\|"
    r"|<\|im_start\|>\s*assistant"
    r"|<\|im_end\|>",
    re.IGNORECASE,
)


def _strip_visible_chat_template_artifacts(text: str) -> str:
    return _VISIBLE_CHAT_TEMPLATE_ARTIFACT_RE.sub("", text or "")


def _harmony_suffix_hold_len(text: str) -> int:
    """Return how many trailing chars could be the start of a harmony marker."""
    limit = min(len(text), _HARMONY_MAX_MARKER_LEN - 1)
    for n in range(limit, 0, -1):
        suffix = text[-n:]
        if any(marker.startswith(suffix) for marker in _HARMONY_MARKERS):
            return n
    return 0


class _HarmonyStreamRouter:
    """Route OpenAI harmony analysis/final channels without leaking markers."""

    def __init__(self) -> None:
        self._buf = ""
        self._seen_harmony = False
        self._channel: Optional[str] = None
        self._in_message = False

    def feed(self, text: str) -> List[Tuple[str, bool]]:
        if not text:
            return []
        self._buf += text
        return self._drain(final=False)

    def flush(self) -> List[Tuple[str, bool]]:
        return self._drain(final=True)

    def _append_text(self, out: List[Tuple[str, bool]], text: str) -> None:
        if not text:
            return
        if not self._seen_harmony:
            out.append((text, False))
            return
        if self._in_message:
            # analysis + commentary (tool-call preambles / function-arg bodies)
            # are internal, not user-facing — route them to thinking so they
            # don't leak into the visible answer; only `final` is visible.
            out.append((text, self._channel in ("analysis", "commentary")))

    def _handle_marker(self, match: re.Match[str]) -> None:
        marker = match.group(0)
        self._seen_harmony = True
        if marker.startswith("<|channel|>"):
            self._channel = match.group(1)
            self._in_message = False
        elif marker == "<|message|>":
            self._in_message = True
        else:
            self._in_message = False
            if marker in {"<|end|>", "<|return|>", "<|call|>"}:
                self._channel = None

    def _drain(self, *, final: bool) -> List[Tuple[str, bool]]:
        out: List[Tuple[str, bool]] = []
        while True:
            match = _HARMONY_MARKER_RE.search(self._buf)
            if not match:
                break
            self._append_text(out, self._buf[:match.start()])
            self._handle_marker(match)
            self._buf = self._buf[match.end():]

        hold = 0 if final else _harmony_suffix_hold_len(self._buf)
        emit = self._buf if hold == 0 else self._buf[:-hold]
        self._buf = "" if hold == 0 else self._buf[-hold:]
        self._append_text(out, emit)
        return out


def _stream_delta_event(text: str, *, thinking: bool = False) -> str:
    payload = {"delta": text}
    if thinking:
        payload["thinking"] = True
    return f"data: {json.dumps(payload)}\n\n"


_DEGENERATE_WORD_RE = re.compile(r"[A-Za-z0-9_\u0370-\u03ff\u0400-\u04ff]+")


class _DegenerateStreamGuard:
    """Detect local-model token collapse before it floods the UI.

    Some self-hosted models fail by repeating one token forever ("Var Var Var",
    "Summer Summer ..."). This is not a useful response and can burn context,
    browser memory, and GPU time. Keep the guard conservative: only fire on long
    same-token runs or a very dominant repeated token in the recent window.
    """

    def __init__(self, model: str):
        self.model = model or "model"
        self.last_token = ""
        self.same_run = 0
        self.recent_tokens: List[str] = []
        self.total_chars = 0

    def check(self, text: str) -> Optional[str]:
        if not text:
            return None
        self.total_chars += len(text)
        tokens = [t.lower() for t in _DEGENERATE_WORD_RE.findall(text) if len(t) >= 2]
        if not tokens:
            return None
        for token in tokens:
            if token == self.last_token:
                self.same_run += 1
            else:
                self.last_token = token
                self.same_run = 1
            self.recent_tokens.append(token)
        if len(self.recent_tokens) > 96:
            self.recent_tokens = self.recent_tokens[-96:]

        reason = None
        if self.same_run >= 28 and self.total_chars >= 100:
            reason = f"repeated '{self.last_token}' {self.same_run} times"
        elif len(self.recent_tokens) >= 72:
            # One pass with a `Counter`, not `max(set(x), key=x.count)`, which
            # counted the 96-token window once per distinct token, on every
            # delta: ~20% of the server's work per streamed token (`py-spy`,
            # 2026-12-23). The count and the threshold are the same.
            top, count = collections.Counter(self.recent_tokens).most_common(1)[0]
            if count >= 60 and count / max(len(self.recent_tokens), 1) >= 0.78:
                reason = f"repeated '{top}' {count}/{len(self.recent_tokens)} recent tokens"
        if not reason and len(self.recent_tokens) >= 80:
            # Phrase loops are common on some local quantized MLX/MoE models:
            # "Also be a software developer mode?" repeated forever will not
            # trip the single-token guard above, but it is still a wedged
            # generation. Require many repeats of the same 4-gram so normal
            # prose/list formatting is not interrupted.
            _min = int(os.getenv("PANTHEON_PHRASE_LOOP_MIN", "0") or "0")  # 0 = OFF: avoid false-positives on templated code/markup
            # Off (the default) asks nothing of the window, so the 4-grams are
            # only counted when the check is on.
            if _min:
                grams = [tuple(self.recent_tokens[i:i + 4]) for i in range(0, len(self.recent_tokens) - 3)]
                if grams:
                    top_gram, gram_count = collections.Counter(grams).most_common(1)[0]
                    if gram_count >= _min:
                        reason = f"repeated phrase '{' '.join(top_gram)}' {gram_count} times"

        if not reason:
            return None

        logger.warning("[degenerate-stream] aborting model=%s reason=%s", self.model, reason)
        message = (
            f"Stopped generation: {self.model} started repeating tokens "
            f"({reason}). Try a different model or lower temperature."
        )
        return f'event: error\ndata: {json.dumps({"status": 502, "text": message, "error": message, "fallback_eligible": False})}\n\n'


def _model_activity_key(url: str, model: str) -> str:
    return f"{(url or '').strip()}|{(model or '').strip()}"

def _same_model_identity(left: str, right: str) -> bool:
    return (left or "").strip().lower() == (right or "").strip().lower()

def _reported_model_name(value) -> str:
    """Return a provider model identifier only when it is usable metadata."""
    return value.strip() if isinstance(value, str) and value.strip() else ""


def _model_actual_event(requested_model: str, reported_model) -> Optional[str]:
    """Build a provenance event when a provider resolves a different model."""
    actual_model = _reported_model_name(reported_model)
    if not actual_model or _same_model_identity(actual_model, requested_model):
        return None
    return f'data: {json.dumps({"type": "model_actual", "requested_model": requested_model, "model": actual_model})}\n\n'


def _annotate_usage_model(usage: dict, requested_model: str, actual_model: str) -> dict:
    """Attach provider model provenance to a normalized usage payload."""
    actual_model = _reported_model_name(actual_model)
    if actual_model:
        usage["model"] = actual_model
        if not _same_model_identity(actual_model, requested_model):
            usage["requested_model"] = requested_model
    return usage


def note_model_activity(url: str, model: str):
    """Record that a real upstream request used this endpoint/model."""
    if not url or not model:
        return
    _model_activity[_model_activity_key(url, model)] = time.time()

def seconds_since_model_activity(url: str, model: str) -> Optional[float]:
    """Seconds since the endpoint/model was last used in this process."""
    ts = _model_activity.get(_model_activity_key(url, model))
    if not ts:
        return None
    return max(0.0, time.time() - ts)

def _host_key(url: str) -> str:
    from urllib.parse import urlsplit
    s = urlsplit(url)
    return f"{s.scheme}://{s.netloc}" if s.scheme and s.netloc else url

def _is_host_dead(url: str) -> bool:
    key = _host_key(url)
    with _host_health_lock:
        exp = _dead_hosts.get(key)
        if exp is None:
            return False
        if time.time() >= exp:
            _dead_hosts.pop(key, None)
            return False
        return True

# The owner's LM Studio log, 2026-11-07: "Failed to load model
# "qwen/qwen3.8-27b"" seven times in fifteen minutes, each attempt holding the
# server ~17 s before the call fell through to the chat's own Gemma. A model
# the server just said it cannot load is skipped for a while instead of
# asked again on every side call and every turn.
_UNLOADABLE_TTL = 300.0
_unloadable: Dict[Tuple[str, str], float] = {}
_UNLOADABLE_SIGNS = ("failed to load model", "model does not exist",
                     "engine protocol startup was aborted")


def _note_unloadable(url: str, model: str, status: int, text: str) -> bool:
    """Whether the server just said it could not load `model`."""
    low = str(text or "").lower()
    if status >= 400 and model and any(sign in low for sign in _UNLOADABLE_SIGNS):
        with _host_health_lock:
            _unloadable[(_host_key(url), str(model))] = time.time() + _UNLOADABLE_TTL
        logger.warning("[llm] %s could not load %s; skipping it for %ds",
                       _host_key(url), model, int(_UNLOADABLE_TTL))
        return True
    return False


def _clear_unloadable(url: str, model: str) -> None:
    with _host_health_lock:
        _unloadable.pop((_host_key(url), str(model or "")), None)


def _skip_unloadable(url: str, model: str) -> Optional[str]:
    """`_unloadable_reason`, unless the server now has the model loaded or can
    make room for it. Blocking (it reads the server): call it on a worker
    thread, and only once `_unloadable_reason` has said the model is marked.

    `B2580`. The owner, 2026-12-12: *"Says the model can't be loaded, when
    it's already loaded."* A mark from a refused load held for its five
    minutes even after the model was loaded (by hand, or on the server's next
    try), so every chat and Deep Research start on it got this 503. A model
    the server says is loaded clears the mark and the call goes ahead.

    `B2510`. A server that can unload on request lets the call go on too, and
    `_make_room` in the local slot unloads the others first."""
    reason = _unloadable_reason(url, model)
    if reason is None:
        return None
    try:
        from src import model_swap
        if model_swap.is_loaded(url, model):
            _clear_unloadable(url, model)
            logger.info("[llm] %s has %s loaded now; no longer skipping it", _host_key(url), model)
            return None
        if model_swap.may_make_room(url, model):
            return None
    except Exception:
        logger.debug("[model-swap] could not ask %s what it has loaded", url, exc_info=True)
    return reason


async def _make_room(target_url: str, model: str) -> None:
    """`B2510`. Inside the local slot, before the call: unload what has to go
    for `model` to load (`src/model_swap.make_room`). Never stops the call."""
    try:
        from src import model_swap
        refused = _unloadable_reason(target_url, model) is not None
        done = await asyncio.to_thread(model_swap.make_room, target_url, model, refused=refused)
        if refused and done and done.get("unloaded"):
            _clear_unloadable(target_url, model)
    except Exception:
        logger.debug("[model-swap] making room for %s failed", model, exc_info=True)


def _unloadable_reason(url: str, model: str) -> Optional[str]:
    key = (_host_key(url), str(model or ""))
    with _host_health_lock:
        until = _unloadable.get(key)
        if until is None:
            return None
        if time.time() >= until:
            _unloadable.pop(key, None)
            return None
    # `B2580`: the owner's LM Studio showed this model loaded and READY while
    # it kept refusing it; only closing and reopening LM Studio cleared it.
    return (f"{model} could not be loaded on {key[0]} a few minutes ago "
            "(not enough memory beside the model already loaded?); skipped. "
            "If the model server shows it loaded and it still fails, restart the model server.")


def _mark_host_dead(url: str) -> bool:
    """Record a connect failure. Only actually cools the host after
    _HOST_FAIL_THRESHOLD consecutive failures. Returns True if the host
    is now cooled (so callers can log accurately), False if it's still
    within its allowed-failure grace."""
    key = _host_key(url)
    with _host_health_lock:
        n = _host_fails.get(key, 0) + 1
        _host_fails[key] = n
        if n >= _HOST_FAIL_THRESHOLD:
            _dead_hosts[key] = time.time() + DEAD_HOST_COOLDOWN
            return True
        return False

def _clear_host_dead(url: str) -> None:
    key = _host_key(url)
    with _host_health_lock:
        _dead_hosts.pop(key, None)
        _host_fails.pop(key, None)


# Shared async HTTP client. Reusing one client keeps connections warm:
# repeat calls to api.anthropic.com / api.openai.com / openrouter skip the
# 100-500ms TCP+TLS handshake. Lazy init so we bind to the running event loop.
_http_client: Optional[httpx.AsyncClient] = None
_http_limits = httpx.Limits(max_connections=100, max_keepalive_connections=30, keepalive_expiry=30.0)
# `B1014`. httpx reads no range in `NO_PROXY` (`B982`), so a model server on the
# LAN behind an operator's proxy was sent to the proxy. A destination
# `paced_http.direct_mounts` sends direct gets a shared client of its own, kept
# per host so its connections stay warm too (`_client_for`); every other
# destination — all of them, without a proxy or a range — shares the one client,
# as before.
_direct_clients: Dict[str, httpx.AsyncClient] = {}

def _get_http_client() -> httpx.AsyncClient:
    """Return process-wide AsyncClient. Per-request timeout is passed at call time."""
    global _http_client
    if _http_client is None or _http_client.is_closed:
        from src.tls_overrides import llm_verify
        # `{}`: this client carries only destinations `_client_for` found no
        # range for, which the environment routes as it always did.
        _http_client = httpx.AsyncClient(
            limits=_http_limits, http2=False, verify=llm_verify(), mounts={},
        )
    return _http_client


def _client_for(url: str) -> httpx.AsyncClient:
    """The shared client a call to `url` is made with (`B1014`)."""
    from src.paced_http import direct_mounts
    mounts = direct_mounts(url) if url else {}
    if not mounts:
        return _get_http_client()
    key = next(iter(mounts))
    client = _direct_clients.get(key)
    if client is None or client.is_closed:
        from src.tls_overrides import llm_verify
        client = _direct_clients[key] = httpx.AsyncClient(
            limits=_http_limits, http2=False, verify=llm_verify(), mounts=mounts,
        )
    return client

def _get_cached_response(cache_key: str) -> Optional[str]:
    """Get cached response if it exists."""
    return _response_cache.get(cache_key)


def _get_cached_response_model(cache_key: str) -> Optional[str]:
    """Return provider-reported model metadata paired with a cached reply."""
    model = _response_model_cache.get(cache_key)
    return model if isinstance(model, str) and model.strip() else None


def _set_cached_response(
    cache_key: str,
    response: str,
    *,
    actual_model: Optional[str] = None,
) -> None:
    """Store response in cache."""
    if len(_response_cache) > 128:
        keys_to_remove = list(_response_cache.keys())[:64]
        for key in keys_to_remove:
            # pop(), not del: another thread (sync llm_call runs in FastAPI's
            # threadpool) may have already evicted the same snapshotted key,
            # and del would raise KeyError mid-eviction (issue #659).
            _response_cache.pop(key, None)
            _response_model_cache.pop(key, None)
    _response_cache[cache_key] = response
    if isinstance(actual_model, str) and actual_model.strip():
        _response_model_cache[cache_key] = actual_model.strip()
    else:
        _response_model_cache.pop(cache_key, None)

# ── Anthropic native API adapter ──
#
# `D-2026-10-07-02` §1 (`B1259`). `ANTHROPIC_MODELS`, ten `claude-*` names
# written here, stood in for Anthropic's own list wherever a listing was not
# made or did not answer: `list_model_ids`, the agent's `list_models` and
# `chat_with_model`, an unkeyed probe, and `/ping`'s count. Anthropic answers
# `GET /v1/models` for a key (`build_models_url` → `/v1/models`, `x-api-key`
# from `build_headers`), and that answer is the only list now.


def _is_ollama_native_url(url: str) -> bool:
    """Return True for native Ollama API URLs, including Ollama Cloud."""
    try:
        parsed = urlparse(url or "")
    except Exception as e:
        logger.warning("Failed to parse URL for Ollama detection", exc_info=e)
        return False
    host = parsed.hostname or ""
    path = (parsed.path or "").rstrip("/")
    if _host_match(url, "ollama.com"):
        return True
    if path.startswith("/v1"):
        return False
    local_ollama_host = host in LOCAL_SERVER_NAMES or parsed.port == 11434
    return local_ollama_host and (path == "" or path == "/api" or path.startswith("/api/"))


def _is_ollama_openai_compat_url(url: str) -> bool:
    """Return True for local Ollama's OpenAI-compatible /v1 surface.

    Mirrors the host detection used by ``_is_ollama_native_url`` so that the
    two helpers stay in lockstep: a localhost Ollama on a non-default port
    (custom ``OLLAMA_HOST``, reverse proxy, container port remap) is treated
    the same way here as it is on the native ``/api`` path.

    **`B55`: `src/agent_loop.py` has a function of the same name that is
    deliberately narrower**, and merging the two is a mistake in both
    directions. This one is generous on purpose — it decides whether to expect
    Ollama's *thinking* behaviour, and a false positive there costs nothing.
    `agent_loop`'s decides whether to withhold *native tool schemas*, where a
    false positive takes tool calling away from LM Studio on :1234 and a local
    vLLM on :8000; it requires port 11434 for that reason. Two questions, two
    right answers, one unfortunate name — see the docstring there.
    """
    try:
        parsed = urlparse(url or "")
    except Exception:
        return False
    host = parsed.hostname or ""
    path = (parsed.path or "").rstrip("/")
    local_ollama_host = host in LOCAL_SERVER_NAMES or parsed.port == 11434
    return local_ollama_host and (path == "/v1" or path.startswith("/v1/"))


def _ollama_api_root(url: str) -> str:
    """Return a native Ollama API root such as https://ollama.com/api."""
    url = (url or "").strip().rstrip("/")
    parsed = urlparse(url)
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/api/chat"):
        return url[: -len("/chat")]
    if path.endswith("/api/tags"):
        return url[: -len("/tags")]
    if path.endswith("/api/generate"):
        return url[: -len("/generate")]
    if path.endswith("/api"):
        return url
    if path == "":
        return url + "/api"
    if _host_match(url, "ollama.com"):
        root = f"{parsed.scheme}://{parsed.netloc}" if parsed.scheme and parsed.netloc else "https://ollama.com"
        return root.rstrip("/") + "/api"
    return url


def _normalize_ollama_url(url: str) -> str:
    """Ensure a native Ollama URL points at /api/chat."""
    base = _ollama_api_root(url)
    return base.rstrip("/") + "/chat"


def _normalize_openai_chat_url(url: str) -> str:
    """Ensure an OpenAI-compatible base URL points at /chat/completions."""
    base = (url or "").strip().rstrip("/")
    if not base:
        return base
    if base.endswith("/chat/completions") or base.endswith("/completions"):
        return base
    if base.endswith("/models"):
        base = base[: -len("/models")].rstrip("/")
    # `B1750`: a frontier host entered bare (`https://api.x.ai`) gets its API
    # path, as `endpoint_resolver.build_chat_url` gives it.
    try:
        from src.endpoint_resolver import frontier_api_base
        base = frontier_api_base(base)
    except Exception:  # a URL it cannot read is sent as entered
        pass
    return base + "/chat/completions"


def _ollama_normalize_messages(messages: List[Dict]) -> List[Dict]:
    """Adapt Pantheon' canonical OpenAI-style messages to native Ollama /api/chat.

    Two shape mismatches silently break requests:

    1. Tool calls: Pantheon carries `function.arguments` as a JSON *string*.
       Native Ollama expects a JSON *object* and rejects the string form with
       HTTP 400 ("Value looks like object, but can't find closing '}' symbol"),
       aborting every follow-up (tool-result) round. Parse the arguments back
       into an object here, on a shallow copy, leaving non-tool messages
       untouched. The opaque Gemini `extra_content` (thought_signature) is
       dropped — it is meaningless to Ollama and only matters when the
       conversation is replayed to Gemini.

    2. Images (issue #4723): Pantheon carries multimodal user content as an
       OpenAI-style list ``[{type: "text", ...}, {type: "image_url",
       image_url: {url: "data:image/...;base64,XXX"}}, ...]``. Native Ollama
       does not accept a list for ``content`` — it wants ``content`` as a
       string plus a separate ``images`` array of raw base64 strings (no
       ``data:`` prefix). Without this conversion the image blocks pass
       through untouched, the vision-capable model never sees the picture,
       and the user gets "I can't see any image" even though the request
       succeeded.
    """
    out: List[Dict] = []
    for m in messages or []:
        if not isinstance(m, dict):
            out.append(m)
            continue

        nm = dict(m)

        # 1. Tool-call argument strings -> objects.
        tcs = nm.get("tool_calls")
        if tcs:
            new_calls = []
            for tc in tcs:
                fn = tc.get("function") or {}
                args = fn.get("arguments")
                if isinstance(args, str):
                    try:
                        args = json.loads(args) if args.strip() else {}
                    except (json.JSONDecodeError, TypeError):
                        args = {}
                call: Dict = {"function": {"name": fn.get("name", ""), "arguments": args or {}}}
                if tc.get("id"):
                    call["id"] = tc["id"]
                new_calls.append(call)
            nm["tool_calls"] = new_calls

        # 2. Multimodal content list -> native content string + images array.
        content = nm.get("content")
        if isinstance(content, list):
            text_parts: List[str] = []
            images: List[str] = list(nm.get("images") or [])
            for block in content:
                if not isinstance(block, dict):
                    continue
                btype = block.get("type")
                if btype == "text":
                    t = block.get("text")
                    if t:
                        text_parts.append(str(t))
                elif btype == "image_url":
                    url = (block.get("image_url") or {}).get("url", "")
                    if not url:
                        continue
                    if url.startswith("data:"):
                        # Strip the ``data:[...];base64,`` prefix — native
                        # Ollama wants only the base64 bytes.
                        _, _, b64 = url.partition(",")
                        if b64:
                            images.append(b64)
                    else:
                        # Native Ollama images[] is base64-only; it does
                        # not fetch HTTP URLs.  Skip unsupported schemes
                        # rather than sending a non-base64 string that the
                        # model silently ignores.
                        logger.warning(
                            "Skipping non-data image_url (Ollama images[] "
                            "requires base64): %s",
                            url[:80],
                        )
            nm["content"] = "\n".join(text_parts).strip()
            if images:
                nm["images"] = images

        out.append(nm)
    return out


# Backward-compatible alias for callers/tests that imported the older name
# (it only handled tool messages originally — issue #4723 broadened scope).
_ollama_normalize_tool_messages = _ollama_normalize_messages


def _build_ollama_payload(
    model: str,
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
    stream: bool = False,
    tools: Optional[List[Dict]] = None,
    num_ctx: Optional[int] = None,
) -> Dict:
    """Build the JSON payload for Ollama's /api/chat endpoint.

    ``num_ctx`` sets the input context window. Ollama defaults to 2048
    when the option is omitted, so a model with a larger advertised
    window is silently truncated there, and a model with a smaller one
    gets an oversized window it can't service. Pass the discovered
    context length through ``num_ctx``; this builder only emits it when
    the value is trusted (not the ``DEFAULT_CONTEXT`` fallback), so we
    don't guess for unknown models but do tell Ollama the real window
    when we know it — even if it's smaller than 2048.
    """
    payload: Dict = {
        "model": model,
        "messages": _ollama_normalize_messages(messages),
        "stream": stream,
    }
    options: Dict = {}
    if temperature is not None:
        options["temperature"] = temperature
    if max_tokens and max_tokens > 0:
        options["num_predict"] = max_tokens
    if num_ctx is not None and num_ctx > 0 and num_ctx != DEFAULT_CONTEXT:
        options["num_ctx"] = num_ctx
    if options:
        payload["options"] = options
    if tools:
        payload["tools"] = _alias_harmony_tools(tools, model)
    return payload


def _parse_ollama_response(data: dict) -> str:
    message = data.get("message") or {}
    return message.get("content") or data.get("response") or ""


def _host_match(url: str, *domains: str) -> bool:
    """Return True if url's hostname equals any of `domains` or is a subdomain of one.

    Used by helpers that want "is this Anthropic?" / "is this OpenRouter?"
    style checks. Prefer this over substring matching on the URL: the
    substring form gives wrong answers for unrelated paths or query strings
    that happen to contain the domain text.
    """
    if not url:
        return False
    try:
        # rstrip(".") so a fully-qualified host with a trailing dot
        # ("api.anthropic.com.") still matches "anthropic.com".
        host = (urlparse(url).hostname or "").lower().rstrip(".")
    except Exception:
        return False
    if not host:
        return False
    return any(host == d or host.endswith("." + d) for d in domains)


# `P15-07`, the owner's call (`D-2026-10-26-01` §7, `D-2026-10-25-03`: nothing
# evasive). Kimi Code's subscription endpoint (`api.kimi.com/coding/v1`) answers
# only clients that name themselves as one of the coding agents it lists, and
# until this ruling Pantheon re-sent a refused request as `claude-code`,
# `KimiCLI`, `Kilo-Code`, `Roo-Code` and `Cursor` in turn until one got through.
# It sends one name now — its own, as it does to every endpoint — and when the
# service refuses that, the person is told so in words, with what to use instead.
KIMI_CODE_USER_AGENT = PANTHEON_USER_AGENT
KIMI_CODE_REFUSED = (
    "Kimi Code refused Pantheon: its coding plan answers only the coding agents it lists, and "
    "Pantheon sends its own name rather than borrowing another product's. For Kimi models, add a "
    "Moonshot API key endpoint (https://api.moonshot.ai/v1) instead."
)


def _is_kimi_code_url(url: str) -> bool:
    if not url or not _host_match(url, "kimi.com"):
        return False
    try:
        return "/coding" in (urlparse(url).path or "")
    except Exception:
        return False


def _is_kimi_code_access_denied(status: int, body: bytes | str) -> bool:
    if status != 403:
        return False
    text = body.decode("utf-8", errors="replace") if isinstance(body, bytes) else (body or "")
    lower = text.lower()
    return (
        "access_terminated_error" in lower
        or "coding agents" in lower
        or "only available for coding" in lower
    )


def apply_kimi_code_headers(headers: Optional[Dict], url: str) -> Dict[str, str]:
    """Pantheon's own User-Agent on a Kimi Code request (`P15-07`)."""
    h = dict(headers or {})
    if _is_kimi_code_url(url):
        h["User-Agent"] = KIMI_CODE_USER_AGENT
    return h


async def apply_kimi_code_headers_async(client, headers: Optional[Dict], url: str) -> Dict[str, str]:
    """The same, for the streaming path; nothing to ask first any more."""
    return apply_kimi_code_headers(headers, url)


def _kimi_says_so(url: str, r):
    """A Kimi Code refusal of Pantheon's name, as a response whose message is
    the sentence a person reads (`KIMI_CODE_REFUSED`); any other answer as it
    came. Logged once per run of refusals."""
    if not _is_kimi_code_url(url) or not _is_kimi_code_access_denied(r.status_code, r.content):
        return r
    from src.log_once import log_once
    log_once(logger, logging.WARNING, "kimi-code-refused", "%s", KIMI_CODE_REFUSED)
    return httpx.Response(
        403, json={"error": {"message": KIMI_CODE_REFUSED, "type": "access_terminated_error"}},
        request=getattr(r, "request", None) or httpx.Request("POST", url))


def httpx_get_kimi_aware(url: str, headers: Optional[Dict], **kwargs):
    # `B1022`: a model list is asked through `paced_http` (routed and paced),
    # with `httpx.get`'s `follow_redirects=False` kept.
    from src import paced_http
    kwargs.setdefault("follow_redirects", False)
    return _kimi_says_so(url, paced_http.get_sync(url, headers=apply_kimi_code_headers(headers, url),
                                                  **kwargs))


def _post_routed(url: str, headers: Optional[Dict] = None, **kwargs):
    """`B1022`. The non-streamed model call, routed the way `_client_for`
    routes the streamed one (`B1014`): a destination `NO_PROXY` puts in a
    range goes direct (`paced_http.direct_mounts`), every other one as the
    environment says. `httpx.post` built a client that reads no range, so a
    model server on the LAN behind an operator's proxy was sent to the proxy.

    Routed and NOT paced, like its streamed twin: this is the model call
    itself, and a configured provider's completions get everything its
    subscription allows (`Law 16` clause 2) — the limiter is for the calls
    around it (the model list, the probes), which go through `paced_http`.
    `httpx.post`'s other default is kept: no redirect followed. (`headers` is
    named so `check-outbound.py` counts this call among the unpaced ones,
    which it is, on purpose.)

    `B1556`: trust is the streamed twin's, `llm_verify()` — the default store
    plus the operator's `LLM_CA_BUNDLE`. `httpx.post` took the default store
    alone, so a private-CA provider answered a chat and refused every
    `llm_call` (background jobs, the fallback) with `CERTIFICATE_VERIFY_FAILED`.
    A `mounts` entry of `None` uses this client's own transport, so a direct
    route carries the same trust."""
    from src.paced_http import direct_mounts
    from src.tls_overrides import llm_verify
    with httpx.Client(mounts=direct_mounts(url), verify=llm_verify()) as client:
        return client.post(url, headers=headers, **kwargs)


def httpx_post_kimi_aware(url: str, headers: Optional[Dict], **kwargs):
    return _kimi_says_so(url, _post_routed(url, headers=apply_kimi_code_headers(headers, url), **kwargs))


async def httpx_post_kimi_aware_async(client, url: str, headers: Optional[Dict], **kwargs):
    r = await client.post(url, headers=apply_kimi_code_headers(headers, url), **kwargs)
    return _kimi_says_so(url, r)


def _detect_provider(url: str) -> str:
    """Detect the API provider from a configured endpoint URL.

    Matches on hostname (exact or subdomain) rather than substring, so a URL
    that merely contains a provider's domain in its path or query — or a
    look-alike host such as ``anthropic.com.example`` — is not misclassified.
    Unknown hosts fall back to the OpenAI-compatible default, which the
    majority of providers implement.
    """
    if _is_ollama_native_url(url):
        return "ollama"
    if _host_match(url, "anthropic.com"):
        return "anthropic"
    if _host_match(url, "opencode.ai/zen/go"):
        return "opencode-go"
    if _host_match(url, "opencode.ai/zen"):
        return "opencode-zen"
    if _host_match(url, "openrouter.ai"):
        return "openrouter"
    if _host_match(url, "groq.com"):
        return "groq"
    if _host_match(url, "nvidia.com"):
        return "nvidia"
    if _host_match(url, "moonshot.ai") or _host_match(url, "moonshot.cn"):
        return "moonshot"
    from src.chatgpt_subscription import is_chatgpt_subscription_base
    if is_chatgpt_subscription_base(url):
        return "chatgpt-subscription"
    from src.copilot import is_copilot_base
    if is_copilot_base(url):
        return "copilot"
    if _host_match(url, "cerebras.ai"):
        return "cerebras"
    if _host_match(url, "mistral.ai"):
        return "mistral"
    return "openai"


def _is_self_hosted_openai_compatible(url: str) -> bool:
    """True for custom/local OpenAI-compatible servers (llama.cpp, LM Studio,
    vLLM, text-generation-webui, etc.) as opposed to cloud APIs.

    Used to gate llama.cpp-server-specific payload extras (``session_id``,
    ``cache_prompt``) used for KV-cache slot affinity (issue #2927). Strict
    cloud providers reject unrecognized top-level fields (api.openai.com
    returns 400, Mistral returns 422 "extra_forbidden", issue #3793), and any
    unknown OpenAI-compatible host used to be treated as self-hosted, so those
    fields leaked to every strict provider added as a custom endpoint.

    A server only counts as self-hosted when it also resolves as local:
    loopback/private/tailscale host, or the endpoint explicitly configured
    with kind "local". A self-hosted server exposed via a public hostname
    loses the affinity hint unless its endpoint kind is set to "local" -
    a lost perf hint, versus a hard 4xx on every request the other way.
    """
    if _detect_provider(url) != "openai" or _host_match(url, "openai.com"):
        return False
    from src.model_context import is_local_endpoint
    return is_local_endpoint(url)


def _apply_local_cache_affinity(payload: Dict, url: str, session_id: Optional[str]) -> None:
    """Add llama.cpp-server slot-affinity hints to an outgoing payload, in place.

    As diagnosed in issue #2927, llama.cpp assigns requests to processing
    slots via LRU when no stable identifier is present ("session_id=<empty>
    server-selected (LCP/LRU)"), which means consecutive turns of the same
    chat can land on different slots and lose their cached prefix entirely.
    Sending a stable ``session_id`` (derived from the Pantheon session) lets
    the server keep routing the same conversation to the same slot, and
    ``cache_prompt: true`` asks it to retain/reuse the prefix it already has.

    Both fields are llama.cpp / LM Studio extensions to the OpenAI schema; we
    only set them for self-hosted OpenAI-compatible endpoints (never
    api.openai.com or other cloud providers, which reject unrecognized
    top-level request fields).
    """
    if not session_id:
        return
    if not _is_self_hosted_openai_compatible(url):
        return
    payload.setdefault("session_id", str(session_id))
    payload.setdefault("cache_prompt", True)


def _apply_local_profiles(payload: Dict, url: str, target_url: str, model: str,
                          session_id: Optional[str], explicit_params=frozenset()) -> None:
    """`B1588`. The OpenAI-shaped payload's two local rewrites, in the order
    both doors apply them: the slot-affinity hints, then the local-MiniMax
    profile. Each asks whether the endpoint is local, which reads the endpoint
    table, so an async door hands this whole call to a worker thread rather
    than reading the table on the event loop."""
    _apply_local_cache_affinity(payload, url, session_id)
    # `B2476`: the model's own top-p, before the profile, whose is a default.
    _model_settings.apply_to_payload(payload, url, model)
    _apply_local_generation_stability(payload, target_url, model, explicit_params)


def _is_local_minimax_mlx_request(url: str, model: str) -> bool:
    """Local MLX MiniMax-family endpoints need conservative sampling defaults.

    The OpenAI-compatible MLX server accepts repetition/frequency penalties.
    Some large quantized MiniMax/MoE ports otherwise fall into visible reasoning
    loops ("Also be...", "No.", etc.) even for trivial prompts.
    """
    if not model:
        return False
    m = model.lower()
    if "minimax" not in m and "mini-max" not in m:
        return False
    try:
        from src.model_context import is_local_endpoint
        return is_local_endpoint(url)
    except Exception:
        return False


#: The local MiniMax profile's temperature, for a request nobody chose one for.
MINIMAX_PROFILE_TEMPERATURE = 0.2


def _minimax_profile_temperature(asked) -> float:
    """The temperature the local MiniMax profile sends when nobody chose one.

    At most `MINIMAX_PROFILE_TEMPERATURE` (0.2) — the quantized MLX ports loop
    above it — and **an asked-for 0 is sent as 0.2 too, on purpose**. `B936`:
    this was `min(float(t or 0.2), 0.2)`, which reads like a `None` guard that
    caught 0 by accident, and `P2-13` left it byte for byte because every path
    nobody chose had to stay as it was. Decided now, and kept: the callers that
    ask for 0 are internal — mail triage (`routes/email_pollers.py`), calendar
    parsing, the research classifiers, the completion verifier and two
    scheduled-task actions — unattended jobs on the owner's GPU, and greedy
    decoding is the classic repetition-loop trigger this profile exists to
    stop, where a loop runs to `max_tokens` with nobody watching. Nothing about it is silent any more: the run receipt records the
    0.2 that was sent (`B933`). A person who chooses 0 in a preset is honoured,
    as every chosen temperature is (`explicit_params`, `P2-13`); this is only
    the no-choice default. Anything unreadable is 0.2, as before.
    """
    if asked is None or asked == 0:
        return MINIMAX_PROFILE_TEMPERATURE
    try:
        return min(float(asked), MINIMAX_PROFILE_TEMPERATURE)
    except (TypeError, ValueError):
        return MINIMAX_PROFILE_TEMPERATURE


# ── `B934` · the operator's local token ceiling, on every door ─────────────
#
# `local_inference_max_tokens` (`P3-21`, `D-2026-09-08-02`) is how many tokens
# THIS MACHINE will generate for one local reply. Until this row only the agent
# path read it (`agent_loop._resolve_local_lifts`), and the local MiniMax
# profile below filled an unset `max_tokens` with a literal 2048 on every door —
# so a ceiling an operator typed never reached chat mode or `/api/chat`, and
# never reached a local MiniMax with no preset anywhere, the agent's door
# included. Measured by `w5-local` (pinned 32,768): a preset's 4096 was sent
# 4096 in chat mode and `/api/chat` and 32,768 in Agent mode, and a local MiniMax
# with no preset was sent 2048 on all three.
#
# The owner's call (`D-2026-10-01-04`): **the operator's ceiling wins
# everywhere.** A ceiling a person typed (`setting_is_explicit`, `H08`'s pin)
# applies on chat mode, Agent mode and `/api/chat` by the agent path's own rule —
# `runtime_limits.lift_cap`, the preset a floor under the ceiling, only where
# the local lift applies — and it replaces the 2048. **Where nobody typed one,
# nothing changes on any door**: the 2048 stays, the chat doors send the preset's
# number, and the agent path keeps lifting to the shipped 1,000,000 as it did.
#
# Two readings, stated rather than discovered. A typed **0** means "no lift"
# (the setting's own documentation), so it changes nothing anywhere and the 2048
# stays — 0 is not a length. And the 2048 is one guard, read by every caller of
# the profile, so a call on a local MiniMax that names no length is held to the
# typed ceiling too, not only a chat turn. Measured 2026-10-01: of the 55 call
# sites of the seven entry points (`llm_call`, `llm_call_async`, `stream_llm`
# and their four fallback wrappers) in `src/`, `routes/` and `core/`, 47 name a
# length or forward the caller's; the 8 that do not are the document
# processor, `ai_interaction`, the teacher's two, `session_tools`, the two
# model-interaction tools and the webhook route. The run receipt says which
# number was sent (`B933`).
LOCAL_MAX_TOKENS_KEY = "local_inference_max_tokens"
LOCAL_MAX_TOKENS_DEFAULT = 1_000_000
#: The local MiniMax profile's `max_tokens` for a request that names none,
#: where nobody typed a ceiling. A loop guard for one model family — the quantized
#: MLX ports repeat themselves — and not a statement about the hardware.
MINIMAX_PROFILE_MAX_TOKENS = 2048


def typed_local_max_tokens_ceiling() -> Optional[int]:
    """The local-inference ceiling a person typed, or ``None`` when nobody did.

    `setting_is_explicit` and then the stored value — `H08`'s shape, not a bare
    `get_setting`, which cannot tell a typed number from one the first settings
    save materialised (`B20`/`H06`). Unreadable, unparseable or negative is
    ``None``: a broken settings file is treated as one nobody typed into, which
    is the shipped behaviour on every door.
    """
    try:
        from src.settings import get_setting, setting_is_explicit
        if not setting_is_explicit(LOCAL_MAX_TOKENS_KEY):
            return None
        ceiling = int(get_setting(LOCAL_MAX_TOKENS_KEY, LOCAL_MAX_TOKENS_DEFAULT))
    except Exception:
        logger.debug("B934: could not read %s", LOCAL_MAX_TOKENS_KEY, exc_info=True)
        return None
    return ceiling if ceiling >= 0 else None


def _local_lift_applies(url: str) -> bool:
    """Whether a request to *url* gets the local-inference lift — the question
    the agent loop asks through `set_local_mode` (`B929`), asked of a URL."""
    try:
        from src.runtime_limits import unlimited_for
        return unlimited_for(is_local_endpoint(url))
    except Exception:
        return False


def local_door_max_tokens(asked, url: str):
    """`B934`. The `max_tokens` a chat door sends *url*, given the preset's.

    With a ceiling a person typed and the local lift on for *url*, the agent
    path's rule: `lift_cap`, so the preset is a floor under the ceiling and an
    unset value stays unset (the MiniMax profile then fills it with the ceiling,
    `_minimax_profile_max_tokens`). Otherwise exactly *asked* — so an install
    where nobody typed one sends what it always sent, and a cloud candidate in a
    fallback chain is never handed a local machine's number.
    """
    ceiling = typed_local_max_tokens_ceiling()
    if ceiling is None or not _local_lift_applies(url):
        return asked
    from src.runtime_limits import lift_cap
    return lift_cap(asked, ceiling, unlimited=True, pinned=False)


def _minimax_profile_max_tokens() -> int:
    """The length the local MiniMax profile fills an unset `max_tokens` with.

    A ceiling a person typed, where the local lift is on — the profile only
    runs for a local endpoint, so "on" is `unlimited_for(True)`, which
    `PANTHEON_UNLIMITED_LOCAL=0` turns off. Otherwise, and for a typed 0 (no
    lift), `MINIMAX_PROFILE_MAX_TOKENS`.
    """
    ceiling = typed_local_max_tokens_ceiling()
    if not ceiling:
        return MINIMAX_PROFILE_MAX_TOKENS
    try:
        from src.runtime_limits import unlimited_for
        lifted = unlimited_for(True)
    except Exception:
        lifted = False
    return ceiling if lifted else MINIMAX_PROFILE_MAX_TOKENS


def _apply_local_generation_stability(payload: Dict, url: str, model: str,
                                      explicit_params=frozenset()) -> None:
    """The local-MiniMax sampling profile, as defaults under a person's choice.

    `P2-13`. MiniMax MLX quantized ports fall into visible reasoning and
    repetition loops above 0.2, so this profile exists and stays. What changed
    is who it overrides. It used to overwrite ``temperature`` unconditionally —
    ``min(t, 0.2)`` — because a payload dict cannot say whether *0.9* was
    somebody's choice or a default, and so a person who picked a warmer
    character and pointed it at their own MiniMax box silently got 0.2.

    ``explicit_params`` is that missing fact (`D-2026-08-26-06`: *"thread an
    explicit_params set from the payload builder; the clamp becomes a
    setdefault for everything else"*). A parameter named in it is the person's
    and is left exactly as sent; everything else gets this profile. For
    ``temperature`` that is the clamp as it was, byte for byte, so every caller
    that names nothing — every background job, every internal call, and chat
    with no preset — gets the same payload as before. The other keys were
    ``setdefault`` already and keep that; ``max_tokens`` is only ever filled
    where the payload has none, which is `D-2026-09-08-02`'s rule too: a number
    on local inference belongs to the machine, so a preset never names it here.

    Only the chat routes pass a non-empty set today, from the preset the person
    chose (``routes/chat_helpers.extract_preset``). The Anthropic ceiling in
    ``_build_anthropic_payload`` does not read this and must not: that API
    refuses anything above 1.0, which is a provider's rule, not a default.
    """
    if not _is_local_minimax_mlx_request(url, model):
        return
    if "temperature" in payload and "temperature" not in (explicit_params or ()):
        # MiniMax MLX quantized ports are very sensitive to chat/agent
        # harness size. Without a choice from the person, local MiniMax
        # gets a compatibility clamp or trivial prompts can fall into
        # visible reasoning/repetition loops.
        payload["temperature"] = _minimax_profile_temperature(payload.get("temperature"))
    payload.setdefault("top_p", 0.9)
    payload.setdefault("top_k", 20)
    payload.setdefault("repetition_penalty", 1.12)
    payload.setdefault("repetition_context_size", 256)
    payload.setdefault("frequency_penalty", 0.08)
    payload.setdefault("frequency_context_size", 256)
    payload.setdefault("presence_penalty", 0.02)
    payload.setdefault("presence_context_size", 256)
    payload.setdefault("stop", ["<|im_end|>", "<|endoftext|>", "</s>"])
    # A max_tokens of 0 means "server default/unbounded" for many local
    # endpoints. Keep simple chats from running forever when the model loops —
    # at 2048, or at the ceiling a person typed (`B934`).
    if not payload.get("max_tokens") and not payload.get("max_completion_tokens"):
        payload["max_tokens"] = _minimax_profile_max_tokens()


def _provider_headers(provider: str, headers: Optional[Dict] = None) -> Dict[str, str]:
    h = {"Content-Type": "application/json"}
    if isinstance(headers, dict):
        h.update(headers)
    if provider == "openrouter":
        h.setdefault("HTTP-Referer", "https://github.com/ImPanick/pantheon")
        h.setdefault("X-OpenRouter-Title", "Pantheon")
    if provider == "copilot":
        # Ensure the Copilot-required headers are present even when the caller
        # didn't pass pre-built headers (e.g. model listing). build_headers()
        # already injects these for the live chat path; setdefault keeps any
        # request-specific values (x-initiator/vision) the caller set.
        from src.copilot import copilot_headers
        for k, v in copilot_headers(None).items():
            h.setdefault(k, v)
    return h


def _provider_label(url: str) -> str:
    """Human-friendly provider name for error messages."""
    if not url:
        return "provider"
    if _host_match(url, "anthropic.com"): return "Anthropic"
    if _host_match(url, "ollama.com"): return "Ollama Cloud"
    if _host_match(url, "x.ai"): return "xAI"
    if _host_match(url, "openai.com"): return "OpenAI"
    if _host_match(url, "openrouter.ai"): return "OpenRouter"
    if _host_match(url, "opencode.ai/zen/go"): return "OpenCode Go"
    if _host_match(url, "opencode.ai/zen"): return "OpenCode Zen"
    if _host_match(url, "groq.com"): return "Groq"
    from src.chatgpt_subscription import is_chatgpt_subscription_base
    if is_chatgpt_subscription_base(url): return "ChatGPT Subscription"
    from src.copilot import is_copilot_base
    if is_copilot_base(url): return "GitHub Copilot"
    if _host_match(url, "cerebras.ai"):
        return "cerebras"
    if _host_match(url, "mistral.ai"): return "Mistral"
    if _host_match(url, "deepseek.com"): return "DeepSeek"
    if _host_match(url, "nvidia.com"): return "NVIDIA"
    if _host_match(url, "googleapis.com"): return "Google"
    if _host_match(url, "together.xyz", "together.ai"): return "Together"
    if _host_match(url, "fireworks.ai"): return "Fireworks"
    if _host_match(url, "kimi.com"):
        try:
            if "/coding" in (urlparse(url).path or ""):
                return "Kimi Code"
        except Exception:
            pass
    if _is_ollama_native_url(url): return "Ollama"
    try:
        _parsed_local = urlparse(url)
        host = (_parsed_local.hostname or "").lower()
        port = _parsed_local.port
    except Exception:
        return "provider"
    if host in LOCAL_SERVER_NAMES:
        # A port alone is not authoritative: vLLM, SGLang, llama.cpp and plain
        # OpenAI-compatible servers all routinely share 8000/8080, so naming the
        # serving tool from the port here would mislabel real setups. The tool is
        # identified by probing llama-server's native /props endpoint during
        # discovery (see ModelDiscovery._fingerprint_provider); this stays neutral.
        return "local endpoint"
    return host or "provider"


def _is_openai_hosted_chat_url(url: str) -> bool:
    try:
        parsed = urlparse(url or "")
    except Exception:
        return False
    path = (parsed.path or "").rstrip("/")
    return _host_match(url, "openai.com") and path.endswith("/chat/completions")


def _model_disallows_reasoning_effort_with_chat_tools(model: str) -> bool:
    """OpenAI GPT 5.x variants reject reasoning_effort + tools on chat completions."""
    m = (model or "").strip().lower()
    return bool(re.match(r"^(?:openai/)?gpt-5(?:[.\-]\d+)?(?:[-_:].*)?$", m))


# gpt-oss (harmony) ships BUILT-IN tools named `python` and `browser`, invoked
# with the raw body as the argument (`to=python` + bare source), while custom
# functions use `to=functions.NAME` + JSON. A tool we expose under a built-in's
# name therefore gets called with the built-in convention: the model emits raw
# code, the server tries to parse it as JSON, and the whole request dies
# ("error parsing tool call: raw='import sys, ...'"). In streaming mode Ollama
# does not even report it — it truncates the stream, so the turn looks like an
# empty response. `bash` collides the same way in practice.
#
# Measured on gpt-oss:20b via Ollama /v1 with a fixed agentic prompt:
#   tools named python+bash ............ 2/6 succeeded (4 parse failures)
#   python renamed ..................... 5/6
#   python and bash renamed ............ 6/6
#
# So rename the colliding tools on the way out and map the names back on the
# way in. Confined to the transport layer: callers keep using the real names.
_HARMONY_TOOL_ALIASES = {
    "python": "run_python_code",
    "bash": "run_shell_command",
    "browser": "web_browser_tool",
}
_HARMONY_TOOL_ALIASES_REVERSE = {v: k for k, v in _HARMONY_TOOL_ALIASES.items()}


def _is_harmony_model(model: str) -> bool:
    """True for gpt-oss / harmony-format models, which have built-in tool names."""
    return "gpt-oss" in (model or "").lower()


def _alias_harmony_tools(tools: Optional[List[Dict]], model: str) -> Optional[List[Dict]]:
    """Rename tools that collide with harmony built-ins. Returns a copy."""
    if not tools or not _is_harmony_model(model):
        return tools
    out = []
    for t in tools:
        fn = t.get("function") or {}
        alias = _HARMONY_TOOL_ALIASES.get(fn.get("name"))
        if alias:
            t = copy.deepcopy(t)
            t["function"]["name"] = alias
        out.append(t)
    return out


def _unalias_harmony_tool_name(name: str, model: str) -> str:
    """Map an aliased tool name in a model response back to the real name."""
    if not _is_harmony_model(model):
        return name
    return _HARMONY_TOOL_ALIASES_REVERSE.get(name, name)


def _scrub_openai_chat_tool_reasoning(payload: Dict, target_url: str, model: str) -> None:
    if not payload.get("tools"):
        return
    if not _is_openai_hosted_chat_url(target_url):
        return
    if not _model_disallows_reasoning_effort_with_chat_tools(model):
        return
    payload["reasoning_effort"] = "none"


def _normalize_chatgpt_subscription_url(url: str) -> str:
    base = (url or "").strip().rstrip("/")
    if base.endswith("/responses"):
        return base
    return base + "/responses"


def _message_content_as_text(content) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for part in content:
            if not isinstance(part, dict):
                if part:
                    parts.append(str(part))
                continue
            if isinstance(part.get("text"), str):
                parts.append(part["text"])
                continue
            if isinstance(part.get("content"), str):
                parts.append(part["content"])
        return "\n".join(parts)
    return "" if content is None else str(content)


def _chatgpt_subscription_instructions(messages: List[Dict]) -> str:
    instructions = [
        _message_content_as_text(msg.get("content")).strip()
        for msg in messages or []
        if (msg.get("role") or "") == "system"
    ]
    instructions = [part for part in instructions if part]
    if instructions:
        return "\n\n".join(instructions)
    return "You are a helpful AI assistant."


def _build_chatgpt_responses_payload(
    model: str,
    messages: List[Dict],
    temperature: float,
    max_tokens: int,
    *,
    stream: bool = False,
) -> Dict:
    from src.chatgpt_subscription import build_responses_input

    conversation = [msg for msg in (messages or []) if (msg.get("role") or "") != "system"]
    payload: Dict = {
        "model": model,
        "instructions": _chatgpt_subscription_instructions(messages),
        "input": build_responses_input(conversation),
        "stream": stream,
        "store": False,
    }
    # `B1787`: ChatGPT plan Responses requests reject temperature for every
    # model. The common caller still passes its preset value, but this
    # provider must omit the field even for model names outside the known
    # reasoning families.
    # ChatGPT Subscription Codex API does not support max_output_tokens —
    # passing it returns HTTP 400 "Unsupported parameter: max_output_tokens".
    # Do not include it in the payload.
    return payload


def _format_chatgpt_subscription_error(status_code: int, text: str) -> str:
    if status_code in (401, 403):
        return "ChatGPT Subscription credentials expired or were rejected. Reconnect the provider."
    if status_code == 429:
        return "ChatGPT Subscription quota or rate limit was reached. Retry after the upstream limit resets."
    return _format_upstream_error(status_code, text, "https://chatgpt.com/backend-api/codex")


def _format_upstream_error(status: int, body: bytes | str, url: str, *, model: str = "") -> str:
    """Turn an upstream HTTP error into a user-readable sentence.

    Auth failures (401/403) become 'xAI rejected the API key' etc., so the UI
    stops showing raw JSON like '{"error":{"message":"User not found."}}'.
    """
    if isinstance(body, bytes):
        try:
            body = body.decode("utf-8", errors="replace")
        except Exception:
            body = str(body)
    if _is_kimi_code_url(url) and _is_kimi_code_access_denied(status, body):
        return KIMI_CODE_REFUSED   # `P15-07`
    provider = _provider_label(url)
    # Try to pull a message out of the body
    detail = ""
    try:
        j = json.loads(body) if body else {}
        if isinstance(j, dict):
            err = j.get("error") or j
            if isinstance(err, dict):
                detail = (err.get("message") or err.get("detail") or "").strip()
            elif isinstance(err, str):
                detail = err.strip()
    except Exception:
        detail = (body or "").strip()[:240]

    if status in (401, 403):
        msg = f"{provider} rejected the API key"
        if status == 403:
            msg = f"{provider} denied access (403)"
        if detail:
            msg += f" — {detail}"
        msg += ". Check Model Endpoints → {} and re-paste the key.".format(provider)
        return msg
    if status == 404:
        # `B1750`: say which address and which model, so a wrong base URL and
        # a model this key cannot use are told apart without reading logs.
        try:
            _path = urlparse(url or "").path or "/"
        except Exception:
            _path = ""
        where = f" at {_path}" if _path else ""
        named = f" for model '{model}'" if model else ""
        return (f"{provider} returned 404{where}{named} — check the base URL and model name."
                + (f" ({detail})" if detail else ""))
    if status == 429:
        return f"{provider} rate-limited the request (429)." + (f" {detail}" if detail else "")
    if status >= 500:
        return f"{provider} is having an outage (HTTP {status})." + (f" {detail}" if detail else "")
    return f"{provider} returned HTTP {status}" + (f": {detail}" if detail else "")


# `B1989`. What a server answers when it will not take a request's `tools`
# array at all, whatever the request asks: vLLM started without
# `--enable-auto-tool-choice` and `--tool-call-parser` says *'"auto" tool
# choice requires --enable-auto-tool-choice and --tool-call-parser to be set'*,
# and the other wordings are the same refusal from other servers. The markers
# are upstream Odysseus's (`84aa9a91`).
_TOOLS_TRANSPORT_REFUSALS = (
    "enable-auto-tool-choice",
    "tool-call-parser",
    "tool_call_parser",
    "tool choice is not supported",
    "tool_choice is not supported",
    "tools are not supported",
    "function calling is not supported",
    "function_calling is not supported",
)


def tools_transport_refused(error_text: Optional[str]) -> bool:
    """`B1989`. Does this provider error (an `event: error` chunk or its text)
    say the server refuses native tool calls as such? Pure: the agent loop
    decides what a refusal changes, and only for a route nobody declared."""
    text = str(error_text or "").lower()
    return any(marker in text for marker in _TOOLS_TRANSPORT_REFUSALS)

def _uses_max_completion_tokens(model: str) -> bool:
    """Check if a model requires max_completion_tokens instead of max_tokens.

    `B2941`: OpenAI's o-series, GPT-4.5 and every GPT from 5 on. It was a list
    that ended at gpt-5, so GPT-6 was sent the field it refuses."""
    return _request_rules.openai_takes_max_completion_tokens(model)

# OpenAI reasoning models (o1, o3, o4, gpt-5 families) only accept the default
# temperature. Sending any explicit value — even 0.0 — returns HTTP 400
# ("Only the default (1) value is supported"). That otherwise breaks chat when a
# preset sets a non-default temperature, and makes endpoint probing report a
# perfectly good model as failing. For these models we omit the field and let
# the API use its required default. (gpt-4.5 is intentionally excluded — it is
# not a reasoning model and accepts temperature normally.)
_FIXED_TEMPERATURE_MODELS = ("o1", "o3", "o4", "gpt-5", "kimi-for-coding")

def _restricts_temperature(model: str) -> bool:
    """Check if a model rejects any non-default temperature, on any host.

    `B2941`: a Claude from 4.7 on refuses it wherever it is served (OpenRouter,
    Copilot, a LiteLLM), not only on Anthropic's own address."""
    if not model:
        return False
    m = model.lower()
    return any(m.startswith(p) or f"/{p}" in m for p in _FIXED_TEMPERATURE_MODELS) or (
        _request_rules.is_claude_name(model) and _request_rules.claude_takes_no_sampling(model))


# The official Moonshot API fixes temperature at 1.0 in thinking mode and 0.6
# when thinking is explicitly disabled for Kimi K2.5/K2.6; K2.7 and K3 always
# think and take 1.0 alone (`B2941`: those were missing here). Any other
# explicit value returns HTTP 400. Pantheon does not currently send the
# `thinking` mode control, so omit temperature and let Moonshot use its default.
# Keep the gate provider-specific: self-hosted Kimi deployments may accept
# custom sampling values, and older Moonshot models have different defaults.
def _moonshot_rejects_custom_temperature(provider: str, model: str) -> bool:
    """Check if the official Moonshot API fixes temperature for this model."""
    return provider == "moonshot" and _request_rules.kimi_fixes_sampling(model)


def _omit_temperature(provider: str, model: str) -> bool:
    """Check if a request should use the provider's default temperature."""
    return _restricts_temperature(model) or _moonshot_rejects_custom_temperature(
        provider, model
    )


def _anthropic_rejects_temperature(model: str) -> bool:
    """Check if a native-Anthropic model rejects the temperature field.

    Claude 4.7 and later, whichever family (`B2941`); how a version is read out
    of an id, dates and look-alike names included, is `claude_version`'s."""
    return _request_rules.claude_takes_no_sampling(model)

# Reasoning effort level sent to Mistral thinking-capable models. Mistral's
# API accepts "high", "medium", "low", "none" — see
# https://docs.mistral.ai/capabilities/reasoning/. Override via env var
# PANTHEON_MISTRAL_REASONING_EFFORT (e.g. set to "medium" for cheaper chat).
_MISTRAL_REASONING_EFFORT = os.getenv("PANTHEON_MISTRAL_REASONING_EFFORT", "high")

# Models that support structured thinking — may output </think> without opening tag
_THINKING_MODEL_PATTERNS = (
    "qwen3", "qwq", "deepseek-r1", "deepseek-reasoner", "deepseek-v4",
    "minimax", "m2-reap", "gemma", "stepfun", "step-3", "step3",
    "magistral", "mistral-small", "mistral-medium",
)

def _turn_thinking_off(payload: Dict, url: str) -> None:
    """`B1755`. Ask a self-hosted thinking model to answer without reasoning.

    `chat_template_kwargs.enable_thinking` is the Qwen3-family template switch
    llama.cpp's server, vLLM and SGLang read; Ollama's door reads `think`.
    Only sent to a self-hosted server, because a strict cloud API refuses
    fields it does not know (`_is_self_hosted_openai_compatible`, issue #3793).
    """
    if _is_ollama_openai_compat_url(url):
        payload["think"] = False
        # `B2123`. No `return` here. The Ollama test is generous on purpose
        # (any localhost /v1, docstring of `_is_ollama_openai_compat_url`), so
        # LM Studio on :1234 matched it and was sent only `think`, which it
        # does not read: the side calls `B1755` switched off still thought.
        # `reasoning_effort._turn_thinking_on` already sends both; this does too.
    if _is_self_hosted_openai_compatible(url):
        kwargs = dict(payload.get("chat_template_kwargs") or {})
        kwargs["enable_thinking"] = False
        payload["chat_template_kwargs"] = kwargs


def _supports_thinking(model: str) -> bool:
    """Check if model supports structured thinking output."""
    if not model:
        return False
    m = model.lower()
    return any(p in m for p in _THINKING_MODEL_PATTERNS)

def _normalize_mistral_content(content):
    """Mistral returns content as a structured array when reasoning is on:
        [{"type": "thinking", "thinking": [{"type": "text", "text": "..."}], "closed": true},
         {"type": "text", "text": "...final answer..."}]
    Convert to (text, thinking) tuple of plain strings. Pass through strings
    unchanged so non-Mistral OpenAI-compat endpoints are unaffected.
    """
    if isinstance(content, str):
        return content, ""
    if not isinstance(content, list):
        return "", ""
    text_parts = []
    thinking_parts = []
    for block in content:
        if not isinstance(block, dict):
            continue
        btype = block.get("type")
        if btype == "text":
            t = block.get("text", "")
            if t:
                text_parts.append(t)
        elif btype == "thinking":
            inner = block.get("thinking", [])
            if isinstance(inner, list):
                for tb in inner:
                    if isinstance(tb, dict) and tb.get("text"):
                        thinking_parts.append(tb["text"])
            elif isinstance(inner, str):
                thinking_parts.append(inner)
    return "".join(text_parts), "".join(thinking_parts)


def _convert_openai_content_to_anthropic(content):
    """Convert OpenAI multimodal content blocks to Anthropic format.

    Converts image_url blocks (data URI) → Anthropic image blocks.
    Passes text blocks through unchanged.
    """
    if not isinstance(content, list):
        return content
    converted = []
    for block in content:
        if not isinstance(block, dict):
            converted.append(block)
            continue
        if block.get("type") == "image_url":
            url = (block.get("image_url") or {}).get("url", "")
            # Parse data URI: data:image/<fmt>;base64,<data>
            if url.startswith("data:"):
                try:
                    header, b64_data = url.split(",", 1)
                    media_type = header.split(";")[0].replace("data:", "")
                except (ValueError, IndexError):
                    continue
                # fx5-vision: `image/jpg` names no type, and Anthropic takes
                # only `image/jpeg`/`png`/`gif`/`webp` — a picture labelled so
                # (a `.jpg` before the label was fixed, a tool's own label) was
                # a refused request, not a picture.
                if media_type.lower() == "image/jpg":
                    media_type = "image/jpeg"
                converted.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": media_type,
                        "data": b64_data,
                    },
                })
            else:
                # External URL — use Anthropic's URL source
                converted.append({
                    "type": "image",
                    "source": {"type": "url", "url": url},
                })
        elif block.get("type") == "text":
            converted.append(block)
        else:
            converted.append(block)
    return converted


def _build_anthropic_payload(model, messages, temperature, max_tokens, stream=False, tools=None):
    """Convert OpenAI-style messages to Anthropic format."""
    system_parts = []
    chat_messages = []
    for m in messages:
        if m.get("role") == "system":
            system_parts.append(m.get("content") or "")
        elif m.get("role") == "tool":
            # Convert OpenAI tool result to Anthropic format
            chat_messages.append({
                "role": "user",
                "content": [{
                    "type": "tool_result",
                    "tool_use_id": m.get("tool_call_id", ""),
                    "content": m.get("content", ""),
                }],
            })
        elif m.get("role") == "assistant" and isinstance(m.get("tool_calls"), list):
            # Convert OpenAI assistant tool_calls to Anthropic format
            content = []
            if m.get("content"):
                content.append({"type": "text", "text": m["content"]})
            for tc in m["tool_calls"]:
                fn = tc.get("function") or {}
                args_str = fn.get("arguments") or "{}"
                try:
                    args = json.loads(args_str) if isinstance(args_str, str) else args_str
                except (json.JSONDecodeError, TypeError):
                    args = {}
                content.append({
                    "type": "tool_use",
                    "id": tc.get("id", ""),
                    "name": fn.get("name", ""),
                    "input": args,
                })
            chat_messages.append({"role": "assistant", "content": content})
        else:
            # Convert multimodal content (image_url → image) for Anthropic
            content = _convert_openai_content_to_anthropic(m["content"])
            chat_messages.append({"role": m["role"], "content": content})
    # Anthropic only accepts temperature in [0.0, 1.0] and 400s on anything above
    # 1.0. Clamp here (in the Anthropic builder only) so presets/sliders that use
    # the wider OpenAI 0.0-2.0 range — e.g. the shipped "Nietzsche" preset at 1.2
    # — don't hard-break every Claude request. OpenAI's own path is left untouched.
    if temperature is not None:
        temperature = max(0.0, min(temperature, 1.0))
    payload = {
        "model": model,
        "messages": chat_messages,
        "max_tokens": (max_tokens if max_tokens and max_tokens > 0
                       else _request_rules.claude_unset_length(model)),
    }
    # Claude 4.7+ takes no sampling parameters — sending `temperature` (even 0.0)
    # returns HTTP 400. Omit it for those models; older Claude models still take
    # it, though never as `null`.
    if temperature is not None and not _anthropic_rejects_temperature(model):
        payload["temperature"] = temperature
    if system_parts:
        system_text = "\n\n".join(system_parts)
        # Send `system` as a structured text block so we can attach a prompt-cache
        # breakpoint. The agent loop re-sends this same large prefix every round;
        # caching it makes Anthropic re-read it from cache (~90% cheaper, lower TTFB)
        # instead of re-billing it. Skip caching tiny one-off prompts, where the
        # cache-WRITE premium wouldn't pay back (no reuse). Presence of `tools`
        # means an agentic/multi-round call, where the prefix is always reused.
        system_block = {"type": "text", "text": system_text}
        if tools or len(system_text) > 4000:
            system_block["cache_control"] = {"type": "ephemeral"}
        payload["system"] = [system_block]
    if stream:
        payload["stream"] = True
    # Convert OpenAI-format tools to Anthropic format
    if tools:
        anthropic_tools = []
        for t in tools:
            if t.get("type") == "function":
                fn = t["function"]
                anthropic_tools.append({
                    "name": fn["name"],
                    "description": fn.get("description", ""),
                    "input_schema": fn.get("parameters", {"type": "object", "properties": {}}),
                })
        if anthropic_tools:
            # Cache the tool schemas too — they're stable for the whole agent run.
            # The breakpoint caches all tool defs preceding it in the request.
            anthropic_tools[-1]["cache_control"] = {"type": "ephemeral"}
            payload["tools"] = anthropic_tools
    return payload

# Anthropic's `stop_reason` in the words `finish_reason` uses everywhere else.
# `refusal` is a 200 with nothing in it: the model declined.
_ANTHROPIC_FINISH = {"end_turn": "stop", "stop_sequence": "stop", "tool_use": "tool_calls",
                     "max_tokens": "length", "model_context_window_exceeded": "length",
                     "refusal": "content_filter"}


def _build_anthropic_headers(headers):
    """Convert Bearer auth to x-api-key for Anthropic."""
    h = {"Content-Type": "application/json", "anthropic-version": "2023-06-01"}
    if headers:
        for k, v in headers.items():
            if k.lower() == "authorization" and isinstance(v, str) and v.startswith("Bearer "):
                h["x-api-key"] = v[7:]
            else:
                h[k] = v
    return h

def _parse_anthropic_response(data: dict) -> str:
    """Extract text from an Anthropic response.

    The Messages API `content` is an array that can hold more than one text
    block (e.g. text split around a tool_use block, or citation-segmented
    text). Concatenate them all instead of returning only the first, which
    silently dropped the rest of the reply.
    """
    return "".join(
        block.get("text", "")
        for block in data.get("content", [])
        if isinstance(block, dict) and block.get("type") == "text"
    )


def _as_content_blocks(content) -> List[Dict]:
    """Coerce a message `content` into a list of content blocks.

    A list (multimodal: text + image parts) passes through; a non-empty string
    becomes a single text block; None/empty yields no blocks. Used when merging
    consecutive user messages so multimodal content isn't str()-ed away.
    """
    if isinstance(content, list):
        return content
    if content:
        return [{"type": "text", "text": str(content)}]
    return []


def _is_untrusted_context_content(content) -> bool:
    """Whether this content is an `untrusted_context_message` body.

    `FIX-2026-10-09` item 1 / `Law 7`. The shapes moved to
    `src/prompt_security.py`, beside the envelope that writes them, so a new
    envelope cannot be added without this and the merge below seeing it. The
    name stays because five tests and `_sanitize_llm_messages` use it, and
    renaming a working seam to advertise a refactor is churn.
    """
    return is_untrusted_context_content(content)


def _is_framed_context_content(content) -> bool:
    """Whether this message is Pantheon's own framing rather than the person's
    words — an untrusted block, the person's own saved material, or an
    application note. See `src/prompt_security.py`."""
    return is_framed_context_content(content)


_REFERENCE_CONTEXT_BOUNDARY = "Reference context received."


def _sanitize_llm_messages(messages: List[Dict]) -> List[Dict]:
    """Strip Pantheon-only metadata before sending messages to providers.

    Per the OpenAI chat format: user/system messages must have content; a tool
    message needs content + tool_call_id; an assistant message may carry content,
    tool_calls, or both. The old guard required content on every message, which
    dropped a valid assistant message that has only tool_calls — e.g. the
    follow-up message _append_tool_results builds for a no-prose native tool call
    (content=None, since Gemini/Ollama reject tool_calls alongside ""). Dropping
    it leaves the tool result dangling and breaks the next round.
    """
    allowed = {"role", "content", "name", "tool_call_id", "tool_calls", "function_call", "reasoning_content"}
    cleaned = []
    for msg in messages or []:
        if not isinstance(msg, dict):
            continue
        item = {k: v for k, v in msg.items() if k in allowed and v is not None}
        role = item.get("role")
        if not role:
            continue
        if role == "assistant":
            # Re-add an explicit content=None when the message is tool-calls-only
            # (the None was stripped above) so the provider gets the spec-correct
            # `content: null`, not an omitted key.
            if "content" not in item and item.get("tool_calls"):
                item["content"] = None
            if "content" in item or item.get("tool_calls"):
                cleaned.append(item)
        elif role == "tool":
            if "content" in item and "tool_call_id" in item:
                cleaned.append(item)
        elif "content" in item:
            cleaned.append(item)

    # Repair tool-call adjacency before sending to any OpenAI-compatible
    # provider. Trimming/compaction/retries can leave `role:"tool"` messages
    # without their immediately-preceding assistant `tool_calls` parent, which
    # DeepSeek rejects with:
    # "Messages with role 'tool' must be a response to a preceding message with
    # 'tool_calls'". Also strip unanswered assistant tool_calls; some providers
    # reject those as incomplete conversations.
    repaired: List[Dict] = []
    i = 0
    while i < len(cleaned):
        msg = cleaned[i]
        role = msg.get("role")

        if role == "tool":
            # Orphan tool result. There is no valid assistant tool_calls parent
            # immediately before this batch, so it cannot be sent.
            logger.debug("Dropping orphan tool message before provider request")
            i += 1
            continue

        tool_calls = msg.get("tool_calls") if role == "assistant" else None
        if not tool_calls:
            repaired.append(msg)
            i += 1
            continue

        call_ids = [
            str(tc.get("id"))
            for tc in tool_calls
            if isinstance(tc, dict) and tc.get("id")
        ]
        expected = set(call_ids)
        answered_ids = []
        tool_batch = []
        j = i + 1
        while j < len(cleaned) and cleaned[j].get("role") == "tool":
            tid = str(cleaned[j].get("tool_call_id") or "")
            if tid in expected and tid not in answered_ids:
                answered_ids.append(tid)
                tool_batch.append(cleaned[j])
            else:
                logger.debug("Dropping unmatched/duplicate tool message before provider request")
            j += 1

        if not tool_batch:
            plain = {k: v for k, v in msg.items() if k != "tool_calls"}
            # `B2471`: a list of parts (an image the model was shown) is
            # content too; `.strip()` on it raised and lost the turn.
            if _content_present(plain.get("content")):
                repaired.append(plain)
            else:
                logger.debug("Dropping unanswered assistant tool_calls before provider request")
            i = j
            continue

        answered = set(answered_ids)
        pruned_calls = [
            tc for tc in tool_calls
            if isinstance(tc, dict) and str(tc.get("id")) in answered
        ]
        fixed = dict(msg)
        fixed["tool_calls"] = pruned_calls
        if "content" not in fixed:
            fixed["content"] = None
        repaired.append(fixed)
        repaired.extend(tool_batch)
        if len(pruned_calls) != len(tool_calls):
            logger.debug("Pruned unanswered assistant tool_calls before provider request")
        i = j

    # Merge consecutive user messages to satisfy strict role alternation
    # requirements after invalid tool-call fragments have been removed.
    merged: List[Dict] = []
    for item in repaired:
        if not merged:
            merged.append(item)
            continue

        last = merged[-1]
        if last.get("role") == "user" and item.get("role") == "user":
            # `FIX-2026-10-09` item 1. **Never merge across the application's own
            # framing**, in either direction. This used to ask only whether the
            # EARLIER message was an untrusted block, so everything else
            # Pantheon adds as a `user` turn — the delivery register, the
            # date/time, a research injection — was glued to the person's words
            # with `\n\n` and arrived as one turn.
            #
            # Measured on the owner's export
            # (`/work/notes/owner-shots/2026-10-09-osrs-chat-export.md`): a
            # local `gemma-4-26b` received `"How to pitch this reply: …\n\n
            # Research: …"` plus `"[current date/time]\n\n Why are you
            # searching …"`, spent 92 seconds trying to segment it by hand
            # (lines 110-115) and answered the wrong question.
            #
            # Asked of BOTH sides because framing is appended after the person's
            # turn as well as before it (`build_chat_context` inserts the
            # date/time ahead of the latest turn; the agent loop appends tool
            # context after it). Two genuine consecutive person turns still
            # merge — those are both the person's words.
            # `B1401`. Two of Pantheon's **own** framing blocks in a row merge
            # into one, so only the seam against the person's words gets a
            # boundary. The rule above was *"either side is framing → boundary"*,
            # which was right about the seam and wrong about the run: a turn
            # carrying the person's saved material, a capability manifest and
            # two application notes produced **four** boundaries, and every one
            # of them is an `assistant` turn reading "Reference context
            # received."
            #
            # Measured in the owner's LM Studio request logs (2026-10-16):
            # across the four real requests of that session, **5 of 6, 5 of 7,
            # 4 of 7 and 6 of 10** assistant turns were that sentence — 60% to
            # 83% of everything the model could see itself having said. It is a
            # few-shot prime for exactly the behaviour the owner reported, and
            # the model said so in its own reasoning: *"the last few messages
            # from me have been 'Reference context received.' This is because I
            # am acting as an AI assistant following a specific instruction set
            # where many of the inputs are reference material or application
            # notes."* It read its own padding as a description of its job.
            #
            # `FIX-2026-10-09` item 1's property is kept exactly: framing is
            # still never glued to the person's words, in either direction. What
            # changes is that framing glued to **framing** is one block, which
            # is what it already was conceptually — all of it is Pantheon
            # talking, added for this turn, and none of it is a turn the person
            # took.
            #
            # An **untrusted** block is excluded from the merge on either side
            # and keeps its own boundary. Its envelope is a security control
            # with guard markers, and merging anything into the message that
            # carries it is not a thing to do for tidiness (`FORBIDDEN.md`
            # Part 2). So this collapses own material, manifests and notes, and
            # leaves a fetched page or a tool result standing alone.
            _last_framed = _is_framed_context_content(last.get("content"))
            _item_framed = _is_framed_context_content(item.get("content"))
            _either_untrusted = (
                _is_untrusted_context_content(last.get("content"))
                or _is_untrusted_context_content(item.get("content"))
            )
            _both_own_framing = _last_framed and _item_framed and not _either_untrusted
            if (_last_framed or _item_framed) and not _both_own_framing:
                merged.append({"role": "assistant", "content": _REFERENCE_CONTEXT_BOUNDARY})
                merged.append(item)
                continue
            last_copy = dict(last)
            lc = last_copy.get("content")
            ic = item.get("content")
            if isinstance(lc, list) or isinstance(ic, list):
                # Preserve multimodal content blocks (e.g. an image part) by
                # concatenating the block lists. str()-ing a list turned an
                # image message into its Python repr and dropped the image.
                merged_blocks = _as_content_blocks(lc) + _as_content_blocks(ic)
                if merged_blocks:
                    last_copy["content"] = merged_blocks
                else:
                    last_copy.pop("content", None)
            else:
                last_str = str(lc) if lc is not None else ""
                item_str = str(ic) if ic is not None else ""
                new_content = "\n\n".join(part for part in (last_str, item_str) if part)
                if new_content:
                    last_copy["content"] = new_content
                else:
                    last_copy.pop("content", None)
            merged[-1] = last_copy
        elif _folds_into_its_calls(last, item):
            # `B2471`: the model's words and the calls they led to, saved as
            # two assistant turns, go back as the one turn the model wrote.
            # Strict chat templates refuse two assistant turns in a row.
            fixed = dict(item)
            fixed["content"] = "\n\n".join(
                part for part in (last.get("content") or "", item.get("content") or "") if part)
            merged[-1] = fixed
        else:
            merged.append(item)

    return merged


def _content_present(content) -> bool:
    """`B2471`. Whether a message's content holds anything: text that is not
    blank, or at least one part of a list (an image, a file)."""
    if content is None:
        return False
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, (list, tuple)):
        return len(content) > 0
    return bool(content)


def _folds_into_its_calls(last: Dict, item: Dict) -> bool:
    """`B2471`. `last` is plain assistant text and `item` the assistant turn
    with the calls that follow it, both as text, with nothing either side
    must keep apart: no reasoning (`B1797` sends it per turn), and not
    Pantheon's own boundary sentence."""
    if last.get("role") != "assistant" or item.get("role") != "assistant":
        return False
    if last.get("tool_calls") or not item.get("tool_calls"):
        return False
    if last.get("reasoning_content") or item.get("reasoning_content"):
        return False
    lc, ic = last.get("content"), item.get("content")
    if not isinstance(lc, str) or not (ic is None or isinstance(ic, str)):
        return False
    return bool(lc.strip()) and lc != _REFERENCE_CONTEXT_BOUNDARY


def _normalize_anthropic_url(url: str) -> str:
    """Ensure Anthropic URL points to /v1/messages."""
    url = url.rstrip("/")
    if url.endswith("/v1/messages"):
        return url
    if url.endswith("/v1"):
        return url + "/messages"
    return url + "/v1/messages"


def _model_list_base(url: str) -> str:
    """Normalize model/chat URLs to the configured endpoint base."""
    base = (url or "").strip().rstrip("/")
    for suffix in ("/models", "/chat/completions", "/completions", "/v1/messages", "/responses"):
        if base.endswith(suffix):
            base = base[: -len(suffix)].rstrip("/")
    for suffix in ("/chat", "/tags", "/generate"):
        if base.endswith("/api" + suffix):
            base = base[: -len(suffix)].rstrip("/")
    return base


def _parse_model_cache(raw) -> List[str]:
    if not raw:
        return []
    try:
        models = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    if not isinstance(models, list):
        return []
    out = []
    seen = set()
    for item in models:
        mid = str(item or "").strip()
        if not mid or mid in seen:
            continue
        out.append(mid)
        seen.add(mid)
    return out


def _configured_cached_model_ids(
    endpoint_url: str,
    *,
    owner: Optional[str] = None,
    endpoint_id: Optional[str] = None,
) -> List[str]:
    """Return cached models for a configured endpoint matching endpoint_url."""
    target = _model_list_base(endpoint_url)
    if not target:
        return []
    try:
        from src.database import SessionLocal, ModelEndpoint
    except Exception:
        return []
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if endpoint_id:
            q = q.filter(ModelEndpoint.id == endpoint_id)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        rows = q.all()
        for ep in rows:
            if _model_list_base(getattr(ep, "base_url", "")) != target:
                continue
            models = _parse_model_cache(getattr(ep, "cached_models", None) or getattr(ep, "models", None))
            if not models:
                continue
            hidden = set(_parse_model_cache(getattr(ep, "hidden_models", None)))
            return [m for m in models if m not in hidden]
    except Exception:
        return []
    finally:
        try:
            db.close()
        except Exception:
            pass
    return []


def list_model_ids(
    base_chat_url: str,
    timeout: int = LLMConfig.DEFAULT_TIMEOUT,
    headers: Optional[Dict] = None,
    *,
    owner: Optional[str] = None,
    endpoint_id: Optional[str] = None,
) -> List[str]:
    """List available model IDs from an endpoint."""
    cached = _configured_cached_model_ids(base_chat_url, owner=owner, endpoint_id=endpoint_id)
    if cached:
        return cached
    provider = _detect_provider(base_chat_url)
    try:
        h = {}
        if headers:
            h.update(headers)
        if provider == "ollama":
            models_url = _ollama_api_root(base_chat_url) + "/tags"
        else:
            from src.endpoint_resolver import build_models_url

            models_url = build_models_url(base_chat_url)
        r = httpx_get_kimi_aware(models_url, h, timeout=timeout)
        r.raise_for_status()
        data = r.json()
        # Some OpenAI-compatible APIs (e.g. Together) return a bare list here.
        items = data if isinstance(data, list) else (data.get("data") or [])
        model_ids = [m.get("id") for m in items if isinstance(m, dict) and m.get("id")]
        if not model_ids and isinstance(data, dict):
            model_ids = [
                m.get("name") or m.get("model")
                for m in (data.get("models") or [])
                if m.get("name") or m.get("model")
            ]
        return model_ids
    except Exception:
        try:
            if ":11434" in base_chat_url or "ollama" in base_chat_url.lower():
                root = base_chat_url.replace("/v1/chat/completions", "").replace("/chat/completions", "").rstrip("/")
                from src import paced_http   # `B1022`
                r = paced_http.get_sync(root + "/api/tags", timeout=timeout, follow_redirects=False)
                r.raise_for_status()
                return [m.get("name") or m.get("model") for m in (r.json().get("models") or []) if m.get("name") or m.get("model")]
        except Exception as e:
            logger.warning("Failed to fetch model list from configured endpoint", exc_info=e)
        return []

def normalize_model_id(
    endpoint_url: str,
    requested: str,
    timeout: int = LLMConfig.DEFAULT_TIMEOUT,
    *,
    owner: Optional[str] = None,
    endpoint_id: Optional[str] = None,
) -> Optional[str]:
    """Normalize a model ID to match available models."""
    avail = list_model_ids(endpoint_url, timeout, owner=owner, endpoint_id=endpoint_id)
    if not avail:
        return None
    if requested in avail:
        return requested
    import os as _os
    req_base = _os.path.basename(requested.rstrip("/"))
    for a in avail:
        if _os.path.basename(a.rstrip("/")) == req_base:
            return a
    return None

def llm_call(url: str, model: str, messages: List[Dict], temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
             max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS, headers: Optional[Dict] = None,
             timeout: int = LLMConfig.DEFAULT_TIMEOUT, prompt_type: Optional[str] = None,
             explicit_params=frozenset(), thinking: Optional[bool] = None) -> str:
    """Synchronous LLM call with optional prompt type enhancement.

    ``thinking=False`` is `llm_call_async`'s (`B1755`): a self-hosted thinking
    model is asked not to reason, and the answer alone is returned — never its
    reasoning in its place (upstream Odysseus e4cc8ef).

    ``explicit_params`` names the sampling parameters a person chose (`P2-13`,
    see ``_apply_local_generation_stability``); empty for every caller that
    chose nothing on anyone's behalf, which is all of them today.
    """
    _route_locality.check_route(url)   # `B2401`: before anything is sent
    # `B2476`: the model's own settings, under anything someone chose.
    temperature, explicit_params, _model_sampling = _model_settings.resolve(
        url, model, temperature, explicit_params)
    h = _provider_headers(_detect_provider(url))
    # Tolerate headers that arrive as a JSON string (some sessions stored them
    # double-encoded) — otherwise h.update() throws "dictionary update sequence
    # element #0 has length 1; 2 is required".
    if isinstance(headers, str):
        try:
            headers = json.loads(headers)
        except Exception:
            headers = None
    if isinstance(headers, dict):
        h.update(headers)

    messages_copy = _sanitize_llm_messages(messages)

    # Consolidate multiple system messages into one at the start.
    sys_parts = []
    non_sys = []
    for m in messages_copy:
        if m.get("role") == "system":
            sys_parts.append(m.get('content') or '')
        else:
            non_sys.append(m)
    if sys_parts:
        messages_copy = [{"role": "system", "content": "\n\n".join(sys_parts)}] + non_sys
    else:
        messages_copy = non_sys

    provider = _detect_provider(url)
    _asked = max_tokens
    max_tokens = _carried_max_tokens(url, model, max_tokens) if max_tokens else max_tokens   # `B2941`
    _raised, _roomed = _was_raised(_asked, max_tokens), False
    # `P4-25` — before the cache check, deliberately. A turn answered from cache
    # still HAD a configuration, and a receipt that exists only for cache misses
    # is one that goes missing exactly when two runs of the same thing are being
    # compared, which is what receipts are for.
    # The sync `llm_call` takes no `session_id` — background jobs call it,
    # not a chat turn. It still has a configuration worth recording, and
    # the receipt is keyed on `run_id` anyway; the session, when there is
    # one, arrives from the other rows of the same run.
    _capture_run_config(temperature, max_tokens, None, url=url, model=model,
                        explicit_params=explicit_params)

    cache_key = _get_cache_key(
        url, model, messages_copy, temperature, max_tokens, headers=headers,
        explicit_params=explicit_params, sampling=_model_sampling,
    )
    cached_response = _get_cached_response(cache_key)
    if cached_response:
        logger.debug(f"Returning cached response for key: {cache_key}")
        return cached_response

    if provider == "anthropic":
        target_url = _normalize_anthropic_url(url)
        h = _build_anthropic_headers(headers)
        payload = _build_anthropic_payload(model, messages_copy, temperature, max_tokens)
    elif provider == "ollama":
        target_url = _normalize_ollama_url(url)
        payload = _build_ollama_payload(
            model, messages_copy, temperature, max_tokens,
            stream=False, num_ctx=get_context_length(url, model),
        )
        _model_settings.apply_to_payload(payload, url, model, ollama_native=True)   # `B2476`
    elif provider == "openai" and _openai_responses.uses_responses_api(url, model):
        # `B1750`: an OpenAI model served only by /v1/responses.
        target_url = _openai_responses.responses_url(_normalize_openai_chat_url(url))
        payload = _openai_responses.build_payload(model, messages_copy, max_tokens)
    else:
        target_url = _normalize_openai_chat_url(url)
        if provider == "copilot":
            from src.copilot import apply_request_headers
            apply_request_headers(h, messages_copy)
        payload = {
            "model": model,
            "messages": messages_copy,
            "temperature": temperature,
        }
        if _omit_temperature(provider, model):
            payload.pop("temperature", None)
        if max_tokens and max_tokens > 0:
            tok_key = "max_completion_tokens" if _uses_max_completion_tokens(model) else "max_tokens"
            payload[tok_key] = max_tokens
        _model_settings.apply_to_payload(payload, url, model)   # `B2476`, before the profile
        _apply_local_generation_stability(payload, target_url, model, explicit_params)
        if provider == "mistral" and _supports_thinking(model):
            payload["reasoning_effort"] = _MISTRAL_REASONING_EFFORT
        if thinking is False and _supports_thinking(model):
            _turn_thinking_off(payload, url)
    _request_rules.apply_learned(payload, target_url, model)   # `B2941`
    _prompt_cache.apply(payload, provider=provider, url=url, model=model, session_id=None)   # `B2132`
    while True:
        try:
            note_model_activity(target_url, model)
            r = httpx_post_kimi_aware(target_url, h, json=payload, timeout=timeout)
        except Exception as e:
            raise HTTPException(502, f"POST {target_url} failed: {e}")
        if not r.is_success:
            # `B2941`: the server named a field this model does not take, or
            # refused the room it was given to reason in.
            if _learn_refused_field(target_url, model, r.status_code, r.text, payload):
                _request_rules.apply_learned(payload, target_url, model)
                continue
            if _raised and _room_refused(target_url, model, r.status_code, r.text, payload, _asked):
                _raised = False
                continue
            # `B1750`: OpenAI says this model answers only at /v1/responses.
            if _openai_responses.learn_from_refusal(target_url, model, r.status_code, r.text):
                return llm_call(url, model, messages, temperature=temperature, max_tokens=max_tokens,
                                headers=headers, timeout=timeout, prompt_type=prompt_type,
                                explicit_params=explicit_params, thinking=thinking)
            raise HTTPException(502, f"Upstream {target_url} -> {r.status_code}: {r.text}")
        data = r.json()
        try:
            if provider == "openai" and _openai_responses.is_openai_platform_url(target_url) \
                    and target_url.endswith("/responses"):
                response, _calls = _openai_responses.parse_response(data)
            elif provider == "anthropic":
                response = _parse_anthropic_response(data)
            elif provider == "ollama":
                response = _parse_ollama_response(data)
            else:
                msg = data["choices"][0]["message"]
                content = msg.get("content")
                _reasoning = "" if thinking is False else msg.get("reasoning_content")
                if isinstance(content, list):
                    # Mistral structured content — extract thinking + text
                    text_part, thinking_part = _normalize_mistral_content(content)
                    if thinking_part and thinking is not False:
                        response = thinking_part + "\n\n" + (text_part or "")
                    else:
                        response = text_part or _reasoning or ""
                else:
                    response = content or _reasoning or ""
        except Exception:
            raise HTTPException(502, f"Unexpected schema from {target_url}: {str(data)[:400]}")
        if not _roomed and _spent_on_reasoning(url, model, provider, data, _sent_length(payload)):   # `B2941`
            _asked = _sent_length(payload)
            _request_rules.give_room(payload, _request_rules.REASONING_ROOM)
            _raised = _roomed = True
            continue
        if _roomed and _raised:
            _request_rules.learn_room(target_url, model, _sent_length(payload))
        break
    _set_cached_response(cache_key, response)
    return response


def _learn_refused_field(target_url: str, model: str, status: int, body, payload) -> bool:
    """`B2941`. Whether this refusal named a field the request can do without,
    so the caller sends it again (`model_request_rules.learn_from_refusal`)."""
    if not _request_rules.learn_from_refusal(target_url, model, status, body, payload):
        return False
    logger.info("[llm] %s does not take %s for %s; sending without",
                _host_key(target_url),
                ", ".join(sorted(_request_rules.learned(target_url, model))), model)
    return True


def _length_field(payload: Dict) -> Optional[str]:
    """The field this payload carries its reply length in, or None."""
    return next((f for f in ("max_tokens", "max_completion_tokens", "max_output_tokens") if f in payload), None)


def _sent_length(payload: Dict):
    return payload.get(_length_field(payload) or "")


def _was_raised(asked, carried) -> bool:
    """Whether Pantheon asked for more than its caller did, for the reasoning."""
    return bool(asked and carried and asked > 0 and carried > asked)


#: A refusal that is about how long the request or its reply is.
_LENGTH_WORDS = re.compile(r"token|length|context", re.I)


def _room_refused(target_url: str, model: str, status: int, body: str, payload: Dict, asked: int) -> bool:
    """`B2941`. A length Pantheon had raised was refused: put what the server can
    serve, or what the caller asked, into `payload` and say to send it once more."""
    sent = _sent_length(payload)
    if status not in (400, 422) or not sent or not _LENGTH_WORDS.search(body or ""):
        return False
    room = _request_rules.room_refused(target_url, model, body, sent, asked,
                                       servable_max_tokens(status, body, sent))
    _request_rules.give_room(payload, room)
    logger.info("[llm] %s refused max_tokens=%s for %s; asking for %s",
                _host_key(target_url), sent, model, room)
    return True


def _spent_on_reasoning(url: str, model: str, provider: str, data, sent) -> bool:
    """`B2941`. A finished answer with no text in it, cut at the length it was
    given: a hosted model that counts its reasoning against the reply, and is
    worth asking again with room (its caller does so once). A self-hosted
    server is left as it was: there the reasoning is returned beside the answer,
    and a side call turned it off (`B1755`) to keep the person's own GPU free."""
    if provider == "ollama" or not sent or sent >= _request_rules.REASONING_ROOM \
            or not _request_rules.cut_before_answering(data):
        return False
    if provider == "anthropic":
        text = _parse_anthropic_response(data)
    else:
        choices = data.get("choices") or [{}]
        text = (choices[0].get("message") or {}).get("content") or ""
        if isinstance(text, list):
            text = _normalize_mistral_content(text)[0]
        if not text and _is_self_hosted_openai_compatible(url):
            return False
    if str(text).strip():
        return False
    logger.info("[llm] %s spent all %s tokens of a reply on reasoning (%s); asking again with room",
                model, sent, _host_key(url))
    return True


def _candidate_is_configured(candidate) -> bool:
    return bool(
        isinstance(candidate, (tuple, list))
        and len(candidate) == 3
        and isinstance(candidate[0], str)
        and candidate[0].strip()
        and isinstance(candidate[1], str)
        and candidate[1].strip()
    )


def _safe_route_descriptor(value) -> dict:
    value = value if isinstance(value, dict) else {}
    endpoint_id = value.get("endpoint_id")
    endpoint_label = value.get("endpoint_label")
    endpoint_cost_tracked = value.get("endpoint_cost_tracked")
    return {
        "endpoint_id": endpoint_id if isinstance(endpoint_id, str) and endpoint_id else None,
        "endpoint_label": (
            endpoint_label
            if isinstance(endpoint_label, str) and endpoint_label.strip()
            else "Selected route"
        ),
        "endpoint_cost_tracked": (
            endpoint_cost_tracked
            if isinstance(endpoint_cost_tracked, bool)
            else None
        ),
    }


def _dedupe_model_candidates_with_descriptors(candidates, descriptors=None):
    """Dedupe routes and their parallel non-secret descriptors together."""

    seen = []
    out = []
    out_descriptors = []
    descriptors = list(descriptors or [])
    for index, candidate in enumerate(candidates or []):
        if not _candidate_is_configured(candidate):
            continue
        route = (candidate[0], candidate[1], candidate[2] or {})
        if any(route == prior for prior in seen):
            continue
        seen.append(route)
        out.append(candidate)
        raw_descriptor = descriptors[index] if index < len(descriptors) else {}
        out_descriptors.append(_safe_route_descriptor(raw_descriptor))
    return out, out_descriptors


def dedupe_model_candidates(candidates):
    """Filter malformed entries and drop a later repeat of an already-seen
    ``(url, model, headers)`` route, preserving order (first occurrence wins).

    The chain is the primary target followed by any caller-authorized
    fallbacks.  A fallback that repeats the session's current model would
    otherwise make the chain re-attempt the very route that just failed: a
    wasted round-trip plus a spurious ``fallback`` notice for a switch that did
    not happen. Credentials are part of route identity: two configured
    endpoints may intentionally use the same provider URL/model with different
    keys, and rate limiting on one must not discard the other candidate.
    """
    out, _descriptors = _dedupe_model_candidates_with_descriptors(candidates)
    return out


async def llm_call_async_with_fallback(candidates, messages, **kwargs) -> str:
    """Async variant of `llm_call_with_fallback` — same semantics."""
    cands = dedupe_model_candidates(candidates)
    if not cands:
        raise HTTPException(503, "No model endpoint configured")
    last_err = None
    for i, (url, model, headers) in enumerate(cands):
        try:
            return await llm_call_async(url, model, messages, headers=headers, **kwargs)
        except Exception as e:
            last_err = e
            tag = "primary" if i == 0 else "candidate"
            logger.warning(f"[fallback] {tag} {model} failed ({type(e).__name__}); trying next")
            continue
    raise last_err if last_err else HTTPException(503, "All fallback candidates failed")


def _nonstream_error_status(error: Exception) -> Optional[int]:
    """Normalize a non-stream provider failure for explicit fallback policy."""

    status = getattr(error, "status_code", None)
    if not isinstance(status, bool) and status is not None:
        return _normalize_http_status(status)
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        return 503
    if isinstance(error, httpx.ReadTimeout):
        return 504
    return None


async def llm_call_async_with_route_fallback(
    candidates,
    messages,
    *,
    fallback_statuses,
    **kwargs,
):
    """Call an ordered non-stream route chain and return route provenance.

    Unlike the legacy utility helper, this advances only for an explicitly
    eligible status.  A successful empty response still commits the current
    candidate; empty output is not availability evidence.  The third return
    value is the provider-reported model when available, otherwise the exact
    configured candidate model.
    """

    raw_candidates = list(candidates or [])
    if not raw_candidates or not _candidate_is_configured(raw_candidates[0]):
        raise _FallbackIneligibleHTTPException(400, "Selected model endpoint is not configured")
    candidate_request_factory = kwargs.pop("candidate_request_factory", None)
    cands = dedupe_model_candidates(raw_candidates)
    if not cands:
        raise HTTPException(503, "No model endpoint configured")
    eligible_statuses = frozenset(fallback_statuses or ())
    for index, candidate in enumerate(cands):
        url, model, headers = candidate
        try:
            candidate_messages = messages
            candidate_kwargs = kwargs
            if candidate_request_factory is not None:
                request = candidate_request_factory(index, url, model, headers) or {}
                if hasattr(request, "__await__"):
                    request = await request
                candidate_messages = request.get("messages", messages)
                candidate_kwargs = {**kwargs, **(request.get("kwargs") or {})}
            candidate_kwargs = {
                **candidate_kwargs,
                "availability_only_transport": True,
            }
            response = await llm_call_async(
                url,
                model,
                candidate_messages,
                headers=headers,
                return_model_metadata=True,
                **candidate_kwargs,
            )
            actual_model = model
            if (
                isinstance(response, tuple)
                and len(response) == 2
                and isinstance(response[0], str)
            ):
                response, reported_model = response
                if isinstance(reported_model, str) and reported_model.strip():
                    actual_model = reported_model.strip()
            return response, candidate, actual_model
        except Exception as error:
            if getattr(error, "fallback_eligible", None) is False:
                raise
            status = _nonstream_error_status(error)
            if index >= len(cands) - 1 or status not in eligible_statuses:
                raise
            tag = "primary" if index == 0 else "candidate"
            logger.warning(
                "[fallback] %s %s failed with eligible status %s; trying next",
                tag,
                model,
                status,
            )

    raise HTTPException(503, "All fallback candidates failed")


async def llm_call_async(
    url: str,
    model: str,
    messages: List[Dict],
    temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
    max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS,
    headers: Optional[Dict] = None,
    timeout: int = LLMConfig.STREAM_TIMEOUT,
    max_retries: int = LLMConfig.MAX_RETRIES,
    prompt_type: Optional[str] = None,
    session_id: Optional[str] = None,
    workload: Optional[str] = None,
    availability_only_transport: bool = False,
    return_model_metadata: bool = False,
    explicit_params=frozenset(),
    max_tokens_floor: Optional[int] = None,
    thinking: Optional[bool] = None,
    reasoning_level: Optional[str] = None,
    json_schema: Optional[Dict] = None,
) -> str | tuple[str, str]:
    """Asynchronous LLM call using httpx with connection pooling, timeout, retry logic, and performance logging.

    ``json_schema`` (`B2536`, `DR-6`) asks the server to hold the reply to a
    JSON shape: ``response_format`` on the OpenAI-compatible path (LM Studio,
    llama.cpp, vLLM, Ollama's /v1), ``format`` on Ollama's own API. A server
    that refuses the field is sent the request again once without it, so the
    caller's own parsing and repair still decide. Opt-in; Deep Research passes
    it for self-hosted models only.

    ``reasoning_level`` (`B2123`) carries a turn's composer effort into a
    non-streaming call that is part of that turn — the agent loop's closing
    synthesis — so the person's Off or High holds on every request the turn
    makes. Opt-in: the dozens of side calls that pass nothing keep the model's
    default, as before. Applied on the OpenAI-compatible path, which is where
    every self-hosted server answers.

    ``thinking=False`` (`B1755`) asks a self-hosted thinking model not to
    reason first, for small side calls (a chat's title, the next-step
    suggestion) whose answer is a few words. Measured in the owner's LM Studio
    log: a five-word title cost 192 reasoning tokens and the next-step
    suggestion 452, generated on the same GPU the person's own turn needed.

    ``explicit_params`` names the sampling parameters a person chose (`P2-13`,
    see ``_apply_local_generation_stability``). `/api/chat` passes its preset's
    through ``llm_call_async_with_route_fallback``'s kwargs.

    ``max_tokens_floor`` is `stream_llm`'s (`B1029`, `D-2026-10-02-01` §2): with
    it, a length refusal that states what the server can serve is sent once
    more asking for that, even below the preset.
    """
    await _route_locality.check_route_async(url)   # `B2401`: before anything is sent
    # `B2476`: the model's own settings, under anything someone chose. Before
    # the receipt and the cache key, which record what is sent.
    temperature, explicit_params, _model_sampling = await asyncio.to_thread(
        _model_settings.resolve, url, model, temperature, explicit_params)
    if workload is None:
        workload = _DEFAULT_WORKLOAD.get()   # `B2136`
    # `P4-25` — the non-streaming path. `/api/chat` reaches the model through
    # `llm_call_async_with_route_fallback` → here and never touches
    # `stream_llm`, so the first version of this recorded nothing for half
    # the chat surface — receipts with `config: null`, silently. The test
    # only grepped this file for the call, which one entry point satisfies.
    #
    # No `tools=`: this path sends none, and the key is omitted rather than
    # written empty so a diff can tell 'none sent' from 'not looked at'.
    #
    # `B1089`, as `stream_llm`: at most what fits a server that
    # stated its window — before the receipt and the cache key, which both
    # record the number sent. `B1106`: fitted from the length the payload will
    # carry, the local profile's included, which also gives a profile-filled
    # length its `_length_key` below, so a refusal of it is sent again.
    #
    # `B1588`: both read the endpoint table (is it local?) and the receipt is a
    # commit, so they are made on a worker thread, awaited — not on the loop.
    _asked = max_tokens
    max_tokens = await asyncio.to_thread(_carried_max_tokens, url, model, max_tokens,
                                         max_tokens_floor is not None)
    _raised, _roomed = max_tokens_floor is None and _was_raised(_asked, max_tokens), False   # `B2941`
    max_tokens = fitted_max_tokens(url, model, messages, None, max_tokens, max_tokens_floor)
    await _capture_run_config_async(temperature, max_tokens, session_id, url=url, model=model,
                                    explicit_params=explicit_params)

    provider = _detect_provider(url)
    messages_copy = _sanitize_llm_messages(messages)

    # Consolidate multiple system messages into one at the start.
    sys_parts = []
    non_sys = []
    for m in messages_copy:
        if m.get("role") == "system":
            sys_parts.append(m.get('content') or '')
        else:
            non_sys.append(m)
    if sys_parts:
        messages_copy = [{"role": "system", "content": "\n\n".join(sys_parts)}] + non_sys
    else:
        messages_copy = non_sys

    cache_key = _get_cache_key(
        url, model, messages_copy, temperature, max_tokens, headers=headers,
        explicit_params=explicit_params, sampling=_model_sampling,
    )
    if json_schema:   # `B2536`: a held reply is not the same answer as a free one
        cache_key = f"{cache_key}:schema:{hashlib.sha256(json.dumps(json_schema, sort_keys=True).encode()).hexdigest()[:16]}"
    cached_response = _get_cached_response(cache_key)
    if cached_response:
        logger.debug(f"Returning cached response for key: {cache_key}")
        if return_model_metadata:
            return cached_response, (_get_cached_response_model(cache_key) or model)
        return cached_response

    if provider == "chatgpt-subscription" or (
            provider == "openai" and _openai_responses.uses_responses_api(url, model)):
        # `B1750`: an OpenAI Responses-only model goes the same way — through
        # stream_llm's Responses path, its deltas collected.
        # ChatGPT/Codex requires streamed Responses requests even for callers
        # that want a plain string (auto-title, memory extraction, etc.).
        # Reuse stream_llm's validated Codex SSE path and collect deltas.
        parts: List[str] = []
        actual_model = model
        async for chunk in stream_llm(
            url,
            model,
            messages_copy,
            temperature=temperature,
            max_tokens=max_tokens,
            headers=headers,
            timeout=timeout,
            workload=workload,
        ):
            event_is_error = False
            for line in str(chunk).splitlines():
                if line.startswith("event:"):
                    event_is_error = line[6:].strip() == "error"
                    continue
                if not line.startswith("data:"):
                    continue
                raw = line[5:].strip()
                if not raw:
                    continue
                if raw == "[DONE]":
                    response = "".join(parts)
                    _set_cached_response(
                        cache_key,
                        response,
                        actual_model=actual_model,
                    )
                    return (
                        (response, actual_model)
                        if return_model_metadata
                        else response
                    )
                try:
                    data = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if event_is_error or data.get("error") or (data.get("status") and data.get("text")):
                    status = int(data.get("status") or 502)
                    text = data.get("text") or data.get("error") or "ChatGPT Subscription request failed"
                    error_type = (
                        _FallbackIneligibleHTTPException
                        if data.get("fallback_eligible") is False
                        else HTTPException
                    )
                    raise error_type(status, text)
                if data.get("type") == "model_actual":
                    reported_model = data.get("model")
                    if isinstance(reported_model, str) and reported_model.strip():
                        actual_model = reported_model.strip()
                delta = data.get("delta")
                if isinstance(delta, str):
                    parts.append(delta)
        response = "".join(parts)
        _set_cached_response(cache_key, response, actual_model=actual_model)
        return (response, actual_model) if return_model_metadata else response

    _length_key = None   # `B1029`; set only on the OpenAI-compatible payload
    _resent = False
    _schema_key = None   # `B2536`: the field that carries ``json_schema``, if sent
    if provider == "anthropic":
        target_url = _normalize_anthropic_url(url)
        h = _build_anthropic_headers(headers)
        payload = _build_anthropic_payload(model, messages_copy, temperature, max_tokens)
    elif provider == "ollama":
        target_url = _normalize_ollama_url(url)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        # `B1588`: the window is the endpoint table's, or the server's, asked
        # on a worker thread.
        num_ctx = await asyncio.to_thread(get_context_length, url, model)
        payload = _build_ollama_payload(
            model, messages_copy, temperature, max_tokens,
            stream=False, num_ctx=num_ctx,
        )
        await asyncio.to_thread(_model_settings.apply_to_payload, payload, url, model,
                                ollama_native=True)   # `B2476`
        if json_schema:
            payload["format"] = json_schema
            _schema_key = "format"
    else:
        target_url = _normalize_openai_chat_url(url)
        h = _provider_headers(provider, headers)
        if provider == "copilot":
            from src.copilot import apply_request_headers
            apply_request_headers(h, messages_copy)
        payload = {
            "model": model,
            "messages": messages_copy,
            "temperature": temperature,
        }
        if _omit_temperature(provider, model):
            payload.pop("temperature", None)
        if max_tokens and max_tokens > 0:
            tok_key = "max_completion_tokens" if _uses_max_completion_tokens(model) else "max_tokens"
            payload[tok_key] = max_tokens
            _length_key = tok_key   # `B1029`: the field a length refusal is about
        # Suppress thinking for qwen3/gemma4 on Ollama /v1 — same as stream_llm.
        if _is_ollama_openai_compat_url(url) and _supports_thinking(model):
            payload["think"] = False
        if provider == "mistral" and _supports_thinking(model):
            payload["reasoning_effort"] = _MISTRAL_REASONING_EFFORT
        if thinking is False and _supports_thinking(model):
            # Off the loop: the self-hosted test reads the endpoint rows.
            await asyncio.to_thread(_turn_thinking_off, payload, url)   # `B1755`
        elif thinking is None and reasoning_level and reasoning_level != _reasoning_effort.AUTO:
            payload["messages"] = await asyncio.to_thread(
                _reasoning_effort.apply_to_messages, payload["messages"], url, model,
                reasoning_level)   # `B2123`
            await asyncio.to_thread(_reasoning_effort.apply_to_payload, payload, url, model,
                                    reasoning_level)
        await asyncio.to_thread(_apply_local_profiles, payload, url, target_url, model,
                                session_id, explicit_params)   # `B1588`
        if json_schema:
            payload["response_format"] = {"type": "json_schema", "json_schema": {
                "name": "reply", "strict": True, "schema": json_schema}}
            _schema_key = "response_format"

    _request_rules.apply_learned(payload, target_url, model)   # `B2941`
    _length_key = _length_key and _length_field(payload)
    _prompt_cache.apply(payload, provider=provider, url=url, model=model, session_id=session_id)   # `B2132`

    if _is_host_dead(target_url):
        raise HTTPException(503, f"Upstream {_host_key(target_url)} marked unreachable (cooldown active)")
    _skip = _unloadable_reason(target_url, model)
    if _skip:
        _skip = await asyncio.to_thread(_skip_unloadable, target_url, model)
    if _skip:
        raise HTTPException(503, _skip)

    call_timeout = _call_timeout(timeout)
    attempt = 0
    while attempt < max_retries:
        attempt += 1
        start = time.time()
        try:
            async with _local_model_slot(target_url, model, workload):
                note_model_activity(target_url, model)
                client = _client_for(target_url)
                r = await httpx_post_kimi_aware_async(client, target_url, h, json=payload, timeout=call_timeout)
            duration = time.time() - start
            if not r.is_success:
                # `B2941`: the server named a field this model does not take.
                # Once per field, without it; not a retry, so no attempt spent.
                if _learn_refused_field(target_url, model, r.status_code, r.text, payload):
                    _request_rules.apply_learned(payload, target_url, model)
                    _length_key = _length_key and _length_field(payload)
                    await _capture_run_config_async(temperature, max_tokens, session_id, url=url,
                                                    model=model, explicit_params=explicit_params,
                                                    resent=True)
                    attempt -= 1
                    continue
                # And the room it was given to reason in, once.
                if _raised and _room_refused(target_url, model, r.status_code, r.text, payload, _asked):
                    _raised = False
                    await _capture_run_config_async(temperature, _sent_length(payload), session_id, url=url,
                                                    model=model, explicit_params=explicit_params,
                                                    resent=True)
                    attempt -= 1
                    continue
                # `B2536`: a server that does not take the JSON shape is sent
                # the request without it, once. Not a retry either.
                if _schema_key and _schema_key in payload and r.status_code in (400, 422):
                    logger.info("[llm] %s refused %s (%s); sending without it",
                                _host_key(target_url), _schema_key, r.status_code)
                    payload.pop(_schema_key, None)
                    attempt -= 1
                    continue
                # `B1029`, as `stream_llm`: once, asking for what the server
                # said it can serve. Not a retry, so it spends no attempt.
                if _length_key and max_tokens_floor is not None:   # `B1089`
                    _remember_stated_window(r.status_code, r.text, url, model,
                                            _prompt_chars(payload.get("messages")))
                _servable = (
                    servable_max_tokens(r.status_code, r.text, payload.get(_length_key))
                    if _length_key and max_tokens_floor is not None and not _resent else None
                )
                if _servable is not None:
                    logger.info("[llm] %s refused max_tokens=%s; it can serve %s — sending again",
                                _host_key(target_url), payload.get(_length_key), _servable)
                    _resent = True
                    payload[_length_key] = _servable
                    await _capture_run_config_async(temperature, _servable, session_id, url=url,
                                                    model=model, explicit_params=explicit_params,
                                                    resent=True)
                    attempt -= 1
                    continue
                # `B1750`: OpenAI says this model answers only at /v1/responses.
                if _openai_responses.learn_from_refusal(target_url, model, r.status_code, r.text):
                    return await llm_call_async(
                        url, model, messages, temperature=temperature, max_tokens=max_tokens,
                        headers=headers, timeout=timeout, max_retries=max_retries,
                        prompt_type=prompt_type, session_id=session_id, workload=workload,
                        availability_only_transport=availability_only_transport,
                        return_model_metadata=return_model_metadata,
                        explicit_params=explicit_params, max_tokens_floor=max_tokens_floor,
                        thinking=thinking,
                    )
                if (_note_unloadable(target_url, model, r.status_code, r.text)
                        and attempt < max_retries
                        and await asyncio.to_thread(_skip_unloadable, target_url, model) is None):
                    # `B2510`: the server couldn't load it beside what it has
                    # loaded, and can unload on request. The next attempt's
                    # slot unloads the others first.
                    continue
                friendly = _format_upstream_error(r.status_code, r.text, target_url, model=model)
                logger.warning(
                    f"LLM async call to {target_url} failed in {duration:.2f}s "
                    f"(attempt {attempt}): HTTP {r.status_code} {friendly}"
                )
                if r.status_code in (429, 502, 503, 504) and attempt < max_retries:
                    # A 429 is the provider telling us how to stay welcome, and
                    # it usually says exactly how long to wait. Sleeping a flat
                    # 0.5s and retrying was how this used to answer that, three
                    # times in a row, before rolling to the next provider and
                    # doing it again there — an escalation, not a backoff.
                    delay = LLMConfig.RETRY_DELAY
                    if r.status_code == 429:
                        _outbound.observe(
                            _host_key(target_url), 429, dict(r.headers), body_hint=(r.text or "")[:200]
                        )
                        told = _retry_after(r.headers.get("retry-after"))
                        if told is None:
                            told = _reset_after(r.headers.get("x-ratelimit-reset"))
                        # Honour the header when it is short enough to sit
                        # through; when it is long, stop retrying and surface it
                        # so the caller can fall back rather than queue behind a
                        # wait nobody asked for.
                        if told is not None:
                            if told > _RETRY_AFTER_MAX_WAIT:
                                raise HTTPException(r.status_code, friendly)
                            delay = max(delay, told)
                        else:
                            delay = max(delay, LLMConfig.RETRY_DELAY * (2 ** (attempt - 1)))
                    # `P15-10`. Jittered because this is the 429 path: a
                    # provider rate-limiting everyone at once is precisely the
                    # event that synchronises every client's next attempt. The
                    # flat 0.5s connect/read-timeout retries below are left
                    # alone — spreading half a second buys nothing measurable.
                    from src.jitter import jittered as _jittered
                    await asyncio.sleep(_jittered(delay))
                    continue
                raise HTTPException(r.status_code, friendly)
            logger.info(f"LLM async call to {target_url} succeeded in {duration:.2f}s (attempt {attempt})")
            _clear_host_dead(target_url)
            _clear_unloadable(target_url, model)   # `B2580`: it answered, so it loaded
            data = r.json()
            if isinstance(data, dict) and data.get("error"):
                provider_error = data["error"]
                status = _provider_stream_error_status(provider_error, default=400)
                if isinstance(provider_error, dict):
                    detail = provider_error.get("message") or provider_error.get("type") or str(provider_error)
                else:
                    detail = str(provider_error)
                raise HTTPException(status, detail or "Upstream request failed")
            try:
                reported_model = data.get("model") if isinstance(data, dict) else None
                actual_model = (
                    reported_model.strip()
                    if isinstance(reported_model, str) and reported_model.strip()
                    else model
                )
                if provider == "anthropic":
                    response = _parse_anthropic_response(data)
                elif provider == "ollama":
                    response = _parse_ollama_response(data)
                else:
                    msg = data["choices"][0]["message"]
                    content = msg.get("content")
                    # Upstream Odysseus e4cc8ef (#7054): a caller that turned
                    # thinking off wants the answer only. A model that spent
                    # its whole budget reasoning answers "", not its reasoning
                    # handed back as a title, a query or a suggestion.
                    _answer_only = thinking is False
                    _reasoning = "" if _answer_only else msg.get("reasoning_content")
                    if isinstance(content, list):
                        # Mistral structured content — extract thinking + text
                        # (same contract as llm_call / stream_llm; see #5435).
                        text_part, thinking_part = _normalize_mistral_content(content)
                        if thinking_part and not _answer_only:
                            response = thinking_part + "\n\n" + (text_part or "")
                        else:
                            response = text_part or _reasoning or ""
                    else:
                        response = content or _reasoning or ""
                # `B2941`: nothing but reasoning, on a length nobody chose.
                if max_tokens_floor is None and not _roomed and await asyncio.to_thread(
                        _spent_on_reasoning, url, model, provider, data, _sent_length(payload)):
                    _asked = _sent_length(payload)
                    _request_rules.give_room(payload, _request_rules.REASONING_ROOM)
                    _raised = _roomed = True
                    attempt -= 1
                    continue
                if _roomed and _raised:
                    _request_rules.learn_room(target_url, model, _sent_length(payload))
                _set_cached_response(
                    cache_key,
                    response,
                    actual_model=actual_model,
                )
                return (
                    (response, actual_model)
                    if return_model_metadata
                    else response
                )
            except HTTPException:
                raise
            except Exception:
                raise _FallbackIneligibleHTTPException(
                    502,
                    f"Unexpected schema from {target_url}: {str(data)[:400]}",
                )
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            _cooled = _mark_host_dead(target_url)
            duration = time.time() - start
            _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
            logger.warning(f"LLM async connect to {target_url} failed after {duration:.2f}s: {e}{_tail}")
            if _cooled or attempt >= max_retries:
                raise HTTPException(503, f"Cannot reach {_host_key(target_url)}: {e}")
            await asyncio.sleep(LLMConfig.RETRY_DELAY)
        except httpx.ReadTimeout as e:
            duration = time.time() - start
            logger.warning(f"LLM async read timed out after {duration:.2f}s: {e}")
            if attempt >= max_retries:
                raise HTTPException(504, f"POST {target_url} timed out after {max_retries} attempts")
            await asyncio.sleep(LLMConfig.RETRY_DELAY)
        except httpx.PoolTimeout as e:
            duration = time.time() - start
            logger.warning(f"LLM async connection pool timed out after {duration:.2f}s: {e}")
            if availability_only_transport:
                raise HTTPException(
                    504,
                    f"POST {target_url} could not acquire an upstream connection",
                )
            if attempt >= max_retries:
                raise HTTPException(504, f"POST {target_url} timed out after {max_retries} attempts")
            await asyncio.sleep(LLMConfig.RETRY_DELAY)
        except httpx.WriteTimeout as e:
            duration = time.time() - start
            logger.warning(f"LLM async upstream timeout after {duration:.2f}s: {e}")
            if availability_only_transport:
                raise _FallbackIneligibleHTTPException(
                    504,
                    f"POST {target_url} failed during request delivery",
                )
            if attempt >= max_retries:
                raise HTTPException(504, f"POST {target_url} timed out after {max_retries} attempts")
            await asyncio.sleep(LLMConfig.RETRY_DELAY)
        except httpx.ProtocolError as e:
            duration = time.time() - start
            logger.warning(f"LLM async protocol failure after {duration:.2f}s: {e}")
            if availability_only_transport:
                raise _FallbackIneligibleHTTPException(
                    502,
                    f"POST {target_url} failed with a protocol error",
                )
            if attempt >= max_retries:
                raise HTTPException(502, f"POST {target_url} failed after {max_retries} attempts: {e}")
            await asyncio.sleep(LLMConfig.RETRY_DELAY)
        except httpx.NetworkError as e:
            duration = time.time() - start
            logger.warning(f"LLM async network failure after {duration:.2f}s: {e}")
            if availability_only_transport:
                raise _FallbackIneligibleHTTPException(
                    502,
                    f"POST {target_url} failed with a network error",
                )
            if attempt >= max_retries:
                raise HTTPException(502, f"POST {target_url} failed after {max_retries} attempts: {e}")
            await asyncio.sleep(LLMConfig.RETRY_DELAY)
        except httpx.HTTPStatusError as e:
            status = e.response.status_code if e.response is not None else 502
            raise HTTPException(status, str(e))
        except httpx.RequestError as e:
            duration = time.time() - start
            logger.warning(f"LLM async request configuration failed after {duration:.2f}s: {e}")
            raise _FallbackIneligibleHTTPException(
                502,
                f"POST {target_url} could not be configured: {e}",
            )

# `P4-25` — one run_config row per turn, not one per round. A ContextVar rather
# than a module global: two concurrent turns each need their own answer, and a
# global would let the first turn of a busy minute suppress everyone else's.
_run_config_recorded: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "pantheon_run_config_recorded", default=False)

# `P17-08`. **A latent ordering bug in the latch above, and it is worth saying
# how it was found because the first account of it was wrong.** Three call
# sites reach `_capture_run_config`; only `stream_llm` passes `tools`.
# Whichever fires first in a run wins the latch, so a turn that made a
# non-streaming call first — tool selection, a preflight, a titler — writes its
# `run_config` with no tool list and then suppresses the one that has it.
#
# **The corpus does not demonstrate this and I said it did.** Chasing why
# `create_document` was called nineteen times while appearing in one offer
# fingerprint, I wrote that the latch was the cause. Measuring it said
# otherwise: 39 of 40 runs on the owner's deployment recorded a tool list, and
# the real answer is the fenced tool channel, which `run_config` does not
# describe at all (`P17-12`). So this is a bug read out of the source, not out
# of the data — reachable, unproven in the wild, and fixed anyway because the
# cost is one ContextVar and the failure mode is a receipt that quietly
# under-reports (`Law 9`: the number that would have been quoted for it was
# not mine to quote).
#
# The latch now records *whether the capture it kept carried tools*, and a
# later capture that does carry them is allowed through exactly once.
# `events.receipt()` already orders by timestamp and takes the last
# `run_config` for a run, so a second, richer row supersedes the first with no
# reader change — which is why this is one more ContextVar and not a schema.
_run_config_had_tools: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "pantheon_run_config_had_tools", default=False)

# `B1029`. One corrective `run_config` row per turn: the receipt records the
# turn's first request (`P4-25`), and when that request was refused for its
# length and sent again, the receipt's `max_tokens` is the one the answer was
# generated under. `events.receipt()` merges rows with later keys winning, so
# the second row's `sampling` replaces the first's and its tools stay.
_run_config_resent: "contextvars.ContextVar[bool]" = contextvars.ContextVar(
    "pantheon_run_config_resent", default=False)


# `B933`. The providers whose request is built by a builder of its own and never
# passes through `_apply_local_generation_stability` — every other provider is
# sent the OpenAI-compatible payload, which does. A receipt test drives all three
# entry points against the wire, so this set and the builders cannot drift
# apart unnoticed.
_PROVIDERS_WITHOUT_THE_LOCAL_PROFILE = frozenset({"anthropic", "ollama", "chatgpt-subscription"})


def _sent_sampling(url, model, temperature, max_tokens, explicit_params=frozenset()) -> Dict:
    """The sampling a request to `url` carries, as its receipt records it. `B933`.

    `temperature` and `max_tokens` are what the caller asked for. On an
    OpenAI-compatible endpoint the local MiniMax profile then rewrites the
    payload: the temperature held at 0.2 unless the person chose it, a
    `max_tokens` where none was set (2048, or the ceiling a person typed —
    `B934`), and its penalties and stop strings
    added. The receipt recorded the request, not the payload — a chat with no
    preset on local MiniMax was receipted at 1.0 and sent 0.2, against
    `_capture_run_config`'s own claim to record *"the resolved configuration …
    caps applied"* (`Law 10`).

    So the profile itself is run here, on the two values, against the URL the
    payload goes to — one rule for the payload and its receipt (`Law 7`) — and
    the receipt gains the profile's other knobs, which `record_run_config` has
    always had room for. Where the profile does not apply, this is exactly the
    two values asked for, as before.

    `B1028`: and the two other places a payload departs from the request. The
    native Anthropic builder clamps a temperature to 1.0, omits it for Opus 4.7
    and later, and fills a length of 4096 — so its own output is read here,
    the same one-rule move (a Nietzsche 1.2 on Claude was receipted 1.2 and sent
    1.0). And a reasoning model on an OpenAI-shaped endpoint is sent no
    temperature (`_omit_temperature`), so none is receipted: a key the wire did
    not carry is absent, as it is from the payload. Its length rides under
    `max_completion_tokens` there and is kept here under `max_tokens`, the
    receipt's one name for the reply length.
    """
    sampling = {"temperature": temperature, "max_tokens": max_tokens}
    if not url:
        return sampling
    provider = _detect_provider(url)
    if provider == "anthropic":
        payload = _build_anthropic_payload(model, [], temperature, max_tokens)
        _request_rules.apply_learned(payload, _normalize_anthropic_url(url), model)   # `B2941`
        sent = {"max_tokens": payload.get("max_tokens")}
        if "temperature" in payload:
            sent["temperature"] = payload["temperature"]
        return sent
    if provider in _PROVIDERS_WITHOUT_THE_LOCAL_PROFILE:
        return sampling
    # The order the OpenAI-shaped builders apply them in: the reasoning-model
    # omission, the length, then the local profile.
    sent = {"temperature": temperature}
    if _omit_temperature(provider, model):
        sent.pop("temperature", None)
    if max_tokens and max_tokens > 0:
        sent["max_tokens"] = max_tokens
    _apply_local_generation_stability(sent, _normalize_openai_chat_url(url), model,
                                      explicit_params)
    # `B2941`: what this address has refused is not on the wire, so not here.
    for field in _request_rules.learned(_normalize_openai_chat_url(url), model) - {"max_tokens"}:
        sent.pop(field, None)
    sent.setdefault("max_tokens", max_tokens)
    return sent


def _carried_max_tokens(url, model, max_tokens, chosen: bool = False):
    """`B1106`. The reply length a request to `url` will carry: what its caller
    asked, or — where the caller asked for none and the local MiniMax profile
    fills one (`B934`'s typed ceiling, or 2048) — the profile's.

    Read through `_sent_sampling`, the receipt's one rule for what the profile
    does to a payload (`Law 7`), and asked by `stream_llm` and `llm_call_async`
    before they fit the length, write its receipt or build the payload — so the
    resend (`B1029`), the fit (`B1089`) and the receipt see the number that is
    sent. Both doors read the caller's number before, and the profile filled the
    payload after: measured on `7a7f9b2` against a 32,768-window vLLM with
    32,768 typed and no preset, a local MiniMax's chat sent 32,768, was refused,
    and was never sent again (`servable_max_tokens(…, sent=0)` never fires;
    `llm_call_async` had no `_length_key` to act on). The payload itself is
    unchanged: the profile would have filled exactly this number.

    `B2941`: and a length Pantheon picked for a side call (a yes in 20 tokens)
    is given room on a model whose reasoning is counted against it, which
    otherwise answered with nothing. ``chosen`` is the caller saying the number
    is a person's (it passed a ``max_tokens_floor``): theirs is sent as it is."""
    if max_tokens and max_tokens > 0:
        if chosen or not url:
            return max_tokens
        return _request_rules.with_reasoning_room(
            _stream_target_url(url), model, _detect_provider(url), max_tokens)
    # `B1028`: the receipt's rule now also reads the Anthropic builder's 4096,
    # which is that builder's to fill, not a length this door fits or resends.
    if url and _detect_provider(url) in _PROVIDERS_WITHOUT_THE_LOCAL_PROFILE:
        return max_tokens
    carried = _sent_sampling(url, model, LLMConfig.DEFAULT_TEMPERATURE, max_tokens).get("max_tokens")
    return carried or max_tokens


def _capture_run_config(temperature, max_tokens, session_id, *, tools=None,
                        url=None, model=None, explicit_params=frozenset(),
                        resent: bool = False) -> None:
    """Record the resolved configuration for this turn (`P4-25`).

    Called from **every** entry point a chat turn can take, and that plurality
    is the point: the first version lived only in `stream_llm`, so `/api/chat`
    — which goes `llm_call_async_with_route_fallback` → `llm_call_async` and
    never streams — produced receipts with `config: null`. Half the chat
    surface, silently, and the test only grepped this file for the call.

    Here rather than at the caller because this is where the values are
    RESOLVED: defaults merged, caps applied, the tool list assembled. A receipt
    built from what the caller intended records the wrong thing on every path
    that adjusts either, and several do.

    `tools=None` means *this path sends no tools*, and the key is omitted rather
    than written as `[]` — "none were sent" and "we did not look" are different
    facts, and a diff (`P4-28`) that cannot tell them apart is a diff that
    reports a change nobody made.

    `url`, `model` and `explicit_params` are the request's, so the sampling
    recorded is what the payload carries rather than what was asked for
    (`B933`, `_sent_sampling`). Without a `url` it is the two values given.

    `resent` (`B1029`): the request was refused for its length and sent again
    asking for `max_tokens`; written once per turn past the latch, so the
    receipt's sampling is what the turn's first answered request carried.
    """
    try:
        if not _run_config_due(tools, resent):
            return
        _write_run_config(temperature, max_tokens, session_id, tools, url, model, explicit_params)
    except Exception:
        pass   # a receipt is never worth a failed reply


async def _capture_run_config_async(temperature, max_tokens, session_id, *, tools=None,
                                    url=None, model=None, explicit_params=frozenset(),
                                    resent: bool = False) -> None:
    """`_capture_run_config` for the async doors (`llm_call_async`,
    `stream_llm`), which run on the event loop. `B1588`: the row is a commit
    (`record_event`) and its sampling asks whether the endpoint is local (a
    read of the endpoint table), so the write is made on a worker thread and
    awaited. The latch is decided here, on the loop, because it is three
    `ContextVar`s and a worker thread's changes to a copied context are not
    seen by the turn that copied it — decided there, every round of a turn
    would write a row."""
    try:
        if not _run_config_due(tools, resent):
            return
        await asyncio.to_thread(_write_run_config, temperature, max_tokens, session_id, tools,
                                url, model, explicit_params)
    except Exception:
        pass   # a receipt is never worth a failed reply


def _run_config_due(tools, resent: bool) -> bool:
    """The once-per-turn latch both capture doors share (`P4-25`, `P17-08`,
    `B1029`): whether this capture writes a row, marking it written if so."""
    from src.events import current_run_id
    if not current_run_id():
        return False
    if resent:
        if _run_config_resent.get():
            return False
        _run_config_resent.set(True)
    elif _run_config_recorded.get():
        # Already captured. The one thing worth a second row is a tool list
        # the first capture did not have; anything else is a duplicate.
        if not tools or _run_config_had_tools.get():
            return False
    _run_config_recorded.set(True)
    if tools:
        _run_config_had_tools.set(True)
    return True


def _write_run_config(temperature, max_tokens, session_id, tools, url, model,
                      explicit_params) -> None:
    """The row itself, with the sampling the payload carries (`B933`)."""
    from src.events import record_run_config
    record_run_config(
        sampling=_sent_sampling(url, model, temperature, max_tokens, explicit_params),
        tools=tools,
        session_id=session_id,
    )


# ── `B1029` · a server that says what it can serve is sent that ────────────
#
# Agent mode lifts a preset's `max_tokens` on local inference to the machine's
# ceiling (`D-2026-09-08-02`: the preset a floor, 1,000,000 unless an operator
# typed one). vLLM's OpenAI server refuses any request whose prompt plus
# `max_completion_tokens or max_tokens` exceeds its window — `OpenAIServing.
# _validate_input`, read at v0.6.6, v0.8.5, v0.10.1 and v0.11.0, a 400 before a
# token is generated — so with a length-naming preset every Agent-mode request
# to a vLLM failed outright. **Measured** through the real app against a model
# served the way vLLM serves one (window 32,768): Agent mode with Brainstorm
# sent 1,000,000 and the turn ended on the server's 400; no preset, and Chat
# mode, answered.
#
# The refusal states the window and the prompt's size in tokens, counted by the
# server's own tokenizer, so the request is sent once more asking for exactly
# what the server said it can serve — the number vLLM itself uses when no
# length is given. Never above what was asked (the ceiling, typed or not, still
# bounds it), and a server that accepts the number is never asked twice, so
# nothing changes for any endpoint that answered before.
#
# **Below the preset too — the owner's call (`D-2026-10-02-01` §2).** `B1029`
# stopped at the preset's own number (`D-2026-09-08-02`'s floor), so a window
# with less room left than the preset failed outright: measured (the scripted
# model served as vLLM serves a 9,000 window), an Agent-mode Brainstorm turn
# whose prompt the server counted at 7,830 was refused at 1,000,000 and not
# sent again, because the 1,170 it could serve is below 4096 — and Chat mode
# with Brainstorm on a 4,500 window was refused at 4096 the same way. It is
# reachable in ordinary use: the agent's trim reserves at most 2,048 tokens for
# the reply, which leaves less than Code Analyze's 8000 on a full 32k window.
# "When the server refuses and states what it can serve, the request is sent
# once more asking for exactly that, even below the preset — the preset stops
# being a floor in that one case." So the floor is one token, the trim's
# reserve is left as it is, and an unlifted request is sent again too; still
# never for more than was sent.
_CONTEXT_WINDOW_RE = re.compile(r"maximum context length is (\d+) tokens")
_PROMPT_TOKENS_RES = (
    re.compile(r"your request has (\d+) input tokens"),                # v0.10.1, v0.11.0
    re.compile(r"\((\d+) in the messages, \d+ in the completion\)"),   # v0.6.6, v0.8.5
)


def servable_max_tokens(status, raw, sent) -> Optional[int]:
    """The `max_tokens` a server's length refusal says it can serve, when it is
    worth asking again: at least one token and below `sent`. `None` otherwise.

    `raw` is the refusal's body as text. `B1029` and `D-2026-10-02-01` §2,
    above. Whether a request may be sent again at all is its caller's to say
    (`max_tokens_floor`, on `stream_llm` and `llm_call_async`)."""
    try:
        sent = int(sent or 0)
    except (TypeError, ValueError):
        return None
    stated = _stated_window(status, raw)
    if not stated:
        return None
    servable = stated[0] - stated[1]
    return servable if 0 < servable < sent else None


def _stated_window(status, raw) -> Optional[Tuple[int, int]]:
    """`(window, prompt tokens)` as a length refusal states them, or `None`."""
    if status != 400:
        return None
    text = str(raw or "")
    window = _CONTEXT_WINDOW_RE.search(text)
    prompt = next((m for m in (r.search(text) for r in _PROMPT_TOKENS_RES) if m), None)
    if not window or not prompt:
        return None
    return int(window.group(1)), int(prompt.group(1))


# ── `B1089` · a server that stated its window is asked for what fits ──
#
# `B1029`'s resend answers one request at a time, so against a server that
# holds a request to its window every lifted request was refused once before it
# was answered — measured on `0e64d2b`, a ten-round Agent turn on a 32,768
# window (the scripted model served as vLLM serves it): 20 streamed requests, 10
# of them refused, and vLLM logs each refusal with a traceback. The refusal says
# two things worth keeping: the window, and how many tokens the server counted
# in the prompt it was sent. Both are kept, per endpoint and model — the window,
# and the server's tokens per character of that request's messages and tools as
# JSON — and a later request whose caller opts in (`max_tokens_floor`) asks for
# at most `window − ⌈that rate × its own characters⌉`. Three rules, each stated:
#
#   * **It is an estimate, so it never takes a request below its caller's own
#     number** (the preset's). Below that, only the server's own words do
#     (`D-2026-10-02-01` §2): the request goes as asked and the resend answers
#     it exactly. An estimate that is low is caught the same way — refused,
#     sent again, the rate re-learned from the refusal.
#   * **Never above what the caller asked**, so a typed ceiling still bounds it;
#     and a server that took the number never refused it, is never in this
#     table, and is sent exactly what it was sent before (llama.cpp, Ollama,
#     LM Studio).
#   * **Kept for `STATED_WINDOW_TTL_SECONDS`.** A local server can restart with
#     another window (`model_context` re-queries local windows for that
#     reason): a smaller one refuses and is re-learned at once; a larger one is
#     learned when this lapses, and until then a reply may be held to less
#     than the new window allows — never less than the preset.
STATED_WINDOW_TTL_SECONDS = 10 * 60
#: `(target URL, model)` → `(window, tokens per character, monotonic expiry)`.
_stated_windows: Dict[Tuple[str, str], Tuple[int, float, float]] = {}


def _prompt_chars(messages, tools=None) -> int:
    """What a request's prompt is measured in here: its messages and tools as
    JSON, in characters — the server's own count is the rate's numerator."""
    try:
        return len(json.dumps(messages or [], default=str)) + len(json.dumps(tools or [], default=str))
    except (TypeError, ValueError):
        return 0


def _remember_stated_window(status, raw, url: str, model: str, chars: int) -> None:
    """Keep what a length refusal stated about `url`'s window for `model`."""
    stated = _stated_window(status, raw)
    if not stated or chars <= 0 or stated[0] <= 0 or stated[1] <= 0:
        return
    window, prompt = stated
    _stated_windows[(_stream_target_url(url), model)] = (
        window, prompt / chars, time.monotonic() + STATED_WINDOW_TTL_SECONDS)


def fitted_max_tokens(url: str, model: str, messages, tools, asked, floor):
    """The `max_tokens` to ask `url` for, given what its caller `asked`: at most
    what fits the window the server stated, never below `floor` and never above
    `asked`; `asked` itself when there is nothing stated, the caller passed no
    `floor` (did not opt in), or what fits is not between the two. Above."""
    if floor is None or not asked:
        return asked
    key = (_stream_target_url(url), model)
    kept = _stated_windows.get(key)
    if not kept:
        return asked
    window, rate, expires = kept
    if time.monotonic() >= expires:
        _stated_windows.pop(key, None)
        return asked
    chars = _prompt_chars(_sanitize_llm_messages(messages), tools)
    fit = window - math.ceil(rate * chars)
    try:
        least, most = max(int(floor), 1), int(asked)
    except (TypeError, ValueError):
        return asked
    if not least <= fit < most:
        return asked
    logger.info("[llm] %s stated a %s-token window for %s; asking for %s rather than %s",
                _host_key(key[0]), window, model, fit, most)
    return fit


def _stream_target_url(url: str) -> str:
    provider = _detect_provider(url)
    if provider == "anthropic":
        return _normalize_anthropic_url(url)
    if provider == "ollama":
        return _normalize_ollama_url(url)
    if provider == "chatgpt-subscription":
        return _normalize_chatgpt_subscription_url(url)
    return _normalize_openai_chat_url(url)


async def stream_llm(url: str, model: str, messages: List[Dict], temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
                     max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS, headers: Optional[Dict] = None,
                     timeout: int = LLMConfig.STREAM_TIMEOUT, prompt_type: Optional[str] = None,
                     tools: Optional[List[Dict]] = None, session_id: Optional[str] = None,
                     tool_choice_none: bool = False, workload: str = "foreground",
                     explicit_params=frozenset(), max_tokens_floor: Optional[int] = None):
    """`max_tokens_floor` (`B1029`): the preset's own number, passed by a caller
    whose request may be talked down. With it, a length refusal that states what
    the server can serve is sent once more asking for that
    (`servable_max_tokens`) — below this number too, since `D-2026-10-02-01` §2
    (the server's own words are the floor's one exception); without it, as
    before. With it too, a server that has stated its window is asked for at
    most what fits it, never below this number on that estimate
    (`fitted_max_tokens`, `B1089`)."""
    await _route_locality.check_route_async(url)   # `B2401`: before anything is sent
    # `B2476`: the model's own settings, under anything someone chose.
    temperature, explicit_params, _model_sampling = await asyncio.to_thread(
        _model_settings.resolve, url, model, temperature, explicit_params)
    target_url = _stream_target_url(url)
    # `B1106`. The length the payload will carry, the local profile's included,
    # so the fit below and the resend inside judge the number that is sent.
    # `B1588`: on a worker thread, as `llm_call_async`'s.
    _asked = max_tokens
    max_tokens = await asyncio.to_thread(_carried_max_tokens, url, model, max_tokens,
                                         max_tokens_floor is not None)
    _raised_from = _asked if max_tokens_floor is None and _was_raised(_asked, max_tokens) else None
    # Before the receipt, so it records the number sent (`B933`).
    max_tokens = fitted_max_tokens(url, model, messages, tools, max_tokens, max_tokens_floor)
    await _capture_run_config_async(temperature, max_tokens, session_id, tools=tools, url=url,
                                    model=model, explicit_params=explicit_params)

    # The composer's reasoning effort for this turn (`src/reasoning_effort.py`),
    # for the conversation's own calls only: titles, summaries and other
    # background work keep the model's default.
    _reasoning_level = _reasoning_effort.current_level() if workload == "foreground" else _reasoning_effort.AUTO
    async with _local_model_slot(target_url, model, workload):
        async for chunk in _stream_llm_inner(
            url,
            model,
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
            headers=headers,
            timeout=timeout,
            prompt_type=prompt_type,
            tools=tools,
            session_id=session_id,
            tool_choice_none=tool_choice_none,
            explicit_params=explicit_params,
            max_tokens_floor=max_tokens_floor,
            reasoning_level=_reasoning_level,
            raised_from=_raised_from,
        ):
            yield chunk


async def _stream_llm_inner(url: str, model: str, messages: List[Dict], temperature: float = LLMConfig.DEFAULT_TEMPERATURE,
                            max_tokens: int = LLMConfig.DEFAULT_MAX_TOKENS, headers: Optional[Dict] = None,
                            timeout: int = LLMConfig.STREAM_TIMEOUT, prompt_type: Optional[str] = None,
                            tools: Optional[List[Dict]] = None, session_id: Optional[str] = None,
                            tool_choice_none: bool = False, explicit_params=frozenset(),
                            max_tokens_floor: Optional[int] = None,
                            reasoning_level: str = "auto", raised_from: Optional[int] = None):
    """Stream LLM responses with improved error handling.

    Yields SSE chunks:
      - data: {"delta": "text"}           — text content
      - data: {"type": "tool_calls", ...}  — accumulated native tool calls (before DONE)
      - event: error                       — errors
      - data: [DONE]                       — end of stream
    """
    provider = _detect_provider(url)
    messages_copy = _sanitize_llm_messages(messages)

    # Consolidate multiple system messages into one at the start.
    # Some models (e.g. Qwen3.5) reject system messages that aren't first.
    sys_parts = []
    non_sys = []
    for m in messages_copy:
        if m.get("role") == "system":
            sys_parts.append(m.get('content') or '')
        else:
            non_sys.append(m)
    if sys_parts:
        messages_copy = [{"role": "system", "content": "\n\n".join(sys_parts)}] + non_sys
    else:
        messages_copy = non_sys
    # Reasoning effort said in words, where the model's own switch can't say it.
    # On a worker thread: telling a local server from a cloud one can read the
    # endpoints table (`is_local_endpoint`, `B1588`).
    messages_copy = await asyncio.to_thread(
        _reasoning_effort.apply_to_messages, messages_copy, url, model, reasoning_level)

    _via_openai_responses = provider == "openai" and _openai_responses.uses_responses_api(url, model)
    if provider == "anthropic":
        target_url = _normalize_anthropic_url(url)
        h = _build_anthropic_headers(headers)
        payload = _build_anthropic_payload(model, messages_copy, temperature, max_tokens, stream=True, tools=tools)
        await asyncio.to_thread(_reasoning_effort.apply_to_payload, payload, url, model, reasoning_level)
    elif provider == "ollama":
        target_url = _normalize_ollama_url(url)
        h = {"Content-Type": "application/json"}
        if headers:
            h.update(headers)
        num_ctx = await asyncio.to_thread(get_context_length, url, model)   # `B1588`
        payload = _build_ollama_payload(
            model, messages_copy, temperature, max_tokens,
            stream=True, tools=tools, num_ctx=num_ctx,
        )
        await asyncio.to_thread(_model_settings.apply_to_payload, payload, url, model,
                                ollama_native=True)   # `B2476`
        await asyncio.to_thread(_reasoning_effort.apply_to_payload, payload, url, model, reasoning_level)
    elif provider == "chatgpt-subscription":
        target_url = _normalize_chatgpt_subscription_url(url)
        h = _provider_headers(provider, headers)
        payload = _build_chatgpt_responses_payload(model, messages_copy, temperature, max_tokens, stream=True)
        await asyncio.to_thread(_reasoning_effort.apply_to_payload, payload, url, model, reasoning_level)
    elif _via_openai_responses:
        # `B1750`: an OpenAI model served only by /v1/responses.
        target_url = _openai_responses.responses_url(_normalize_openai_chat_url(url))
        h = _provider_headers(provider, headers)
        payload = _openai_responses.build_payload(
            model, messages_copy, max_tokens, stream=True, tools=tools,
            tool_choice_none=tool_choice_none)
        await asyncio.to_thread(_reasoning_effort.apply_to_payload, payload, url, model, reasoning_level)
        _openai_responses.finish_payload(payload, model)
    else:
        target_url = _normalize_openai_chat_url(url)
        payload = {
            "model": model,
            "messages": messages_copy,
            "temperature": temperature,
            "stream": True,
        }
        if _omit_temperature(provider, model):
            payload.pop("temperature", None)
        if provider not in {"openrouter", "groq"}:
            payload["stream_options"] = {"include_usage": True}
        if max_tokens and max_tokens > 0:
            tok_key = "max_completion_tokens" if _uses_max_completion_tokens(model) else "max_tokens"
            payload[tok_key] = max_tokens
        if tools:
            payload["tools"] = _alias_harmony_tools(tools, model)
        elif tool_choice_none:
            payload["tool_choice"] = "none"
        # Mistral thinking-capable models — send reasoning_effort so Mistral
        # activates thinking mode and returns structured reasoning_content.
        # Effort level is configurable via PANTHEON_MISTRAL_REASONING_EFFORT
        # (high / medium / low / none); default "high".
        if provider == "mistral" and _supports_thinking(model):
            payload["reasoning_effort"] = _MISTRAL_REASONING_EFFORT
        # For Ollama's OpenAI-compat /v1 endpoint with thinking models (qwen3,
        # gemma4, etc.), suppress thinking so tool calls aren't swallowed inside
        # <think> blocks. Ollama /v1 accepts "think": false as a top-level param.
        if _is_ollama_openai_compat_url(url) and _supports_thinking(model):
            payload["think"] = False
        await asyncio.to_thread(_apply_local_profiles, payload, url, target_url, model,
                                session_id, explicit_params)   # `B1588`
        # The composer's level replaces the defaults above (Mistral's env
        # level, Ollama's `think: false`); the GPT-5 tools scrub still wins,
        # since the API refuses the pair.
        await asyncio.to_thread(_reasoning_effort.apply_to_payload, payload, url, model, reasoning_level)
        _scrub_openai_chat_tool_reasoning(payload, target_url, model)
        h = _provider_headers(provider, headers)
        if provider == "copilot":
            from src.copilot import apply_request_headers
            apply_request_headers(h, messages_copy)

    _request_rules.apply_learned(payload, target_url, model)   # `B2941`
    _prompt_cache.apply(payload, provider=provider, url=url, model=model, session_id=session_id)   # `B2132`

    async def _again_without_what_was_refused(max_tokens=max_tokens, raised_from=raised_from):
        """`B2941`. The same request once more, now that this address has named a
        field the model does not take; `apply_learned` above leaves it out. Or
        with another length, where the room to reason in was refused."""
        async for _chunk in _stream_llm_inner(
            url, model, messages, temperature=temperature, max_tokens=max_tokens,
            headers=headers, timeout=timeout, prompt_type=prompt_type, tools=tools,
            session_id=session_id, tool_choice_none=tool_choice_none,
            explicit_params=explicit_params, max_tokens_floor=max_tokens_floor,
            reasoning_level=reasoning_level, raised_from=raised_from,
        ):
            yield _chunk

    # Connect budget from LLMConfig.CONNECT_TIMEOUT (env LLM_CONNECT_TIMEOUT).
    # The dead-host cooldown still bounds a genuinely unreachable upstream, so a
    # wider connect budget only affects first contact and stops a brief cold
    # connect blip (offshore/public endpoints) surfacing as a 503 on this stream
    # path, which -- unlike llm_call -- does not retry the connect.
    stream_timeout = _stream_timeout(timeout)

    if _is_host_dead(target_url):
        yield f'event: error\ndata: {json.dumps({"error": f"Upstream {_host_key(target_url)} unreachable (cooldown active)", "status": 503})}\n\n'
        return
    _skip = _unloadable_reason(target_url, model)
    if _skip:
        # `B2580`: as the non-streamed call does, ask the server before
        # refusing; a model it has loaded since is sent to.
        _skip = await asyncio.to_thread(_skip_unloadable, target_url, model)
    if _skip:
        yield f'event: error\ndata: {json.dumps({"error": _skip, "status": 503})}\n\n'
        return
    note_model_activity(target_url, model)
    degenerate_guard = _DegenerateStreamGuard(model)

    # ── ChatGPT Subscription / Codex Responses streaming ──
    # `B1750`: OpenAI's own Responses-only models stream through the same
    # request, their events read by `openai_responses.StreamTranslator`.
    if provider == "chatgpt-subscription" or _via_openai_responses:
        translator = _openai_responses.StreamTranslator() if _via_openai_responses else None
        event_name = ""
        input_tokens = 0
        output_tokens = 0
        _responses_actual_model = ""
        _responses_model_announced = False
        try:
            client = _client_for(target_url)
            async with client.stream('POST', target_url, json=payload, headers=h, timeout=stream_timeout) as r:
                _clear_host_dead(target_url)
                if r.status_code != 200:
                    raw = (await r.aread()).decode(errors="replace")
                    friendly = (_format_upstream_error(r.status_code, raw, target_url, model=model)
                                if translator else
                                _format_chatgpt_subscription_error(r.status_code, raw))
                    yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                    return
                async for line in r.aiter_lines():
                    if not line:
                        continue
                    if line.startswith("event:"):
                        event_name = line[6:].strip()
                        continue
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        data = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    if translator is not None:
                        events = translator.feed(data, event_name)
                        if translator.model and not _responses_model_announced:
                            _responses_model_announced = True
                            model_event = _model_actual_event(model, _reported_model_name(translator.model))
                            if model_event:
                                yield model_event
                        for event in events:
                            if event.startswith('data: {"delta"') and '"thinking"' not in event:
                                _degenerate = degenerate_guard.check(json.loads(event[6:]).get("delta") or "")
                                if _degenerate:
                                    yield _degenerate
                                    return
                            yield event
                        if translator.done:
                            return
                        continue
                    evt = data.get("type") or event_name
                    response_data = data.get("response") or {}
                    reported_model = (
                        response_data.get("model")
                        if isinstance(response_data, dict)
                        else None
                    )
                    reported_model = _reported_model_name(
                        reported_model or data.get("model")
                    )
                    if reported_model:
                        _responses_actual_model = reported_model
                        if not _responses_model_announced:
                            model_event = _model_actual_event(model, reported_model)
                            if model_event:
                                _responses_model_announced = True
                                yield model_event
                    if evt == "response.output_text.delta":
                        delta = data.get("delta") or ""
                        if delta:
                            _degenerate = degenerate_guard.check(delta)
                            if _degenerate:
                                yield _degenerate
                                return
                            yield f'data: {json.dumps({"delta": delta})}\n\n'
                    elif evt == "response.completed":
                        usage = (data.get("response") or {}).get("usage") or data.get("usage") or {}
                        if isinstance(usage, dict):
                            raw_input = (
                                usage.get("input_tokens")
                                if "input_tokens" in usage
                                else usage.get("prompt_tokens", input_tokens)
                            )
                            raw_output = (
                                usage.get("output_tokens")
                                if "output_tokens" in usage
                                else usage.get("completion_tokens", output_tokens)
                            )
                            normalized_usage = _normalize_usage_counts(
                                raw_input,
                                raw_output,
                            )
                            if normalized_usage and (
                                "input_tokens" in usage
                                or "prompt_tokens" in usage
                                or "output_tokens" in usage
                                or "completion_tokens" in usage
                            ):
                                _annotate_usage_model(
                                    normalized_usage,
                                    model,
                                    _responses_actual_model,
                                )
                                yield f'data: {json.dumps({"type": "usage", "data": normalized_usage})}\n\n'
                        yield "data: [DONE]\n\n"
                        return
                    elif evt in ("response.failed", "error"):
                        err = data.get("error") or (data.get("response") or {}).get("error") or {}
                        if evt == "error" and not err:
                            # Responses API ``error`` events carry code/message
                            # at the top level, unlike ``response.failed``.
                            err = {
                                key: data[key]
                                for key in ("type", "code", "message", "status", "status_code", "http_status")
                                if key in data
                            }
                        text = err.get("message") if isinstance(err, dict) else str(err or "ChatGPT Subscription request failed")
                        status = _provider_stream_error_status(err, default=400)
                        yield f'event: error\ndata: {json.dumps({"status": status, "text": text})}\n\n'
                        return
                yield "data: [DONE]\n\n"
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            _cooled = _mark_host_dead(target_url)
            _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
            logger.warning(f"ChatGPT Subscription stream connect to {target_url} failed: {e}{_tail}")
            yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
        except httpx.ReadTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
        except httpx.PoolTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Connection pool timeout", "status": 504})}\n\n'
        except httpx.WriteTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Upstream timeout", "status": 504, "fallback_eligible": False})}\n\n'
        except httpx.ProtocolError:
            yield f'event: error\ndata: {json.dumps({"error": "Upstream protocol error", "status": 502, "fallback_eligible": False})}\n\n'
        except httpx.NetworkError:
            yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502, "fallback_eligible": False})}\n\n'
        except Exception as e:
            logger.error(f"ChatGPT Subscription stream error: {e}")
            yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502, "fallback_eligible": False})}\n\n'
        return

    # ── Native Ollama streaming ──
    if provider == "ollama":
        _ollama_tool_calls: List[Dict] = []
        _harmony_router = _HarmonyStreamRouter()
        _ollama_actual_model = ""
        _ollama_model_announced = False
        try:
            client = _client_for(target_url)
            async with client.stream('POST', target_url, json=payload, headers=h, timeout=stream_timeout) as r:
                _clear_host_dead(target_url)
                if r.status_code != 200:
                    raw = (await r.aread()).decode(errors="replace")
                    friendly = _format_upstream_error(r.status_code, raw, target_url, model=model)
                    yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                    return
                async for line in r.aiter_lines():
                    if not line:
                        continue
                    try:
                        j = json.loads(line)
                    except json.JSONDecodeError:
                        continue
                    if j.get("error"):
                        err = j.get("error")
                        status = _provider_stream_error_status(err, default=400)
                        text = err.get("message") if isinstance(err, dict) else str(err)
                        yield f'event: error\ndata: {json.dumps({"error": text or "Ollama request failed", "status": status})}\n\n'
                        return
                    reported_model = _reported_model_name(j.get("model"))
                    if reported_model:
                        _ollama_actual_model = reported_model
                        if not _ollama_model_announced:
                            model_event = _model_actual_event(model, reported_model)
                            if model_event:
                                _ollama_model_announced = True
                                yield model_event
                    message = j.get("message") or {}
                    thinking = message.get("thinking") or ""
                    if thinking:
                        yield _stream_delta_event(thinking, thinking=True)
                    content = message.get("content") or ""
                    if content:
                        for part, is_thinking in _harmony_router.feed(content):
                            yield _stream_delta_event(part, thinking=is_thinking)
                    for tc in message.get("tool_calls") or []:
                        fn = tc.get("function") or {}
                        if fn.get("name"):
                            _ollama_tool_calls.append({
                                "id": tc.get("id") or f"call_{len(_ollama_tool_calls)}",
                                "name": _unalias_harmony_tool_name(fn.get("name") or "", model),
                                "arguments": json.dumps(fn.get("arguments") or {}),
                            })
                    if j.get("done"):
                        for part, is_thinking in _harmony_router.flush():
                            yield _stream_delta_event(part, thinking=is_thinking)
                        if _ollama_tool_calls:
                            yield f'data: {json.dumps({"type": "tool_calls", "calls": _ollama_tool_calls})}\n\n'
                        if j.get("prompt_eval_count") is not None or j.get("eval_count") is not None:
                            normalized_usage = _normalize_usage_counts(
                                j.get("prompt_eval_count", 0),
                                j.get("eval_count", 0),
                            )
                            if normalized_usage:
                                _annotate_usage_model(
                                    normalized_usage,
                                    model,
                                    _ollama_actual_model,
                                )
                                yield f'data: {json.dumps({"type": "usage", "data": normalized_usage})}\n\n'
                        yield "data: [DONE]\n\n"
                        return
                for part, is_thinking in _harmony_router.flush():
                    yield _stream_delta_event(part, thinking=is_thinking)
                yield "data: [DONE]\n\n"
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            _cooled = _mark_host_dead(target_url)
            _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
            logger.warning(f"Ollama stream connect to {target_url} failed: {e}{_tail}")
            yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
        except httpx.ReadTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
        except httpx.PoolTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Connection pool timeout", "status": 504})}\n\n'
        except httpx.WriteTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Upstream timeout", "status": 504, "fallback_eligible": False})}\n\n'
        except httpx.ProtocolError:
            yield f'event: error\ndata: {json.dumps({"error": "Upstream protocol error", "status": 502, "fallback_eligible": False})}\n\n'
        except httpx.NetworkError:
            yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502, "fallback_eligible": False})}\n\n'
        except Exception as e:
            logger.error(f"Ollama stream error: {e}")
            yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502, "fallback_eligible": False})}\n\n'
        return

    # ── Anthropic streaming ──
    if provider == "anthropic":
        _anth_input_tokens = 0
        _anth_cache_read = 0
        _anth_cache_write = 0
        _anth_output_tokens = 0
        _anth_usage_seen = False
        _anth_actual_model = ""
        _anth_model_announced = False
        _anth_finish_reason = ""
        # Track tool_use blocks: {index: {id, name, arguments_json}}
        _anth_tool_blocks: Dict[int, Dict] = {}
        _anth_block_idx = -1
        _anth_block_type = ""
        try:
            client = _client_for(target_url)
            async with client.stream('POST', target_url, json=payload, headers=h, timeout=stream_timeout) as r:
                _clear_host_dead(target_url)
                if r.status_code != 200:
                    raw = (await r.aread()).decode(errors="replace")
                    if _learn_refused_field(target_url, model, r.status_code, raw, payload):
                        await _capture_run_config_async(temperature, max_tokens, session_id, tools=tools, url=url,
                                                        model=model, explicit_params=explicit_params, resent=True)
                        async for _chunk in _again_without_what_was_refused():
                            yield _chunk
                        return
                    if raised_from and _room_refused(target_url, model, r.status_code, raw, payload, raised_from):
                        _room = _sent_length(payload)
                        await _capture_run_config_async(temperature, _room, session_id, tools=tools, url=url,
                                                        model=model, explicit_params=explicit_params, resent=True)
                        async for _chunk in _again_without_what_was_refused(max_tokens=_room, raised_from=None):
                            yield _chunk
                        return
                    friendly = _format_upstream_error(r.status_code, raw, target_url, model=model)
                    yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                    return
                async for line in r.aiter_lines():
                    # SSE allows "data:value" with no space after the colon
                    # (the space is optional per the spec). Some gateways and
                    # local servers omit it; gating on "data: " dropped their
                    # entire stream.
                    if not line or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or not data.startswith("{"):
                        continue
                    try:
                        j = json.loads(data)
                        evt = j.get("type", "")
                        if evt == "content_block_start":
                            _anth_block_idx = j.get("index", _anth_block_idx + 1)
                            cb = j.get("content_block") or {}
                            _anth_block_type = cb.get("type", "text")
                            if _anth_block_type == "tool_use":
                                _anth_tool_blocks[_anth_block_idx] = {
                                    "id": cb.get("id") or f"call_{_anth_block_idx}",
                                    "name": cb.get("name") or "",
                                    "arguments": "",
                                }
                        elif evt == "content_block_delta":
                            delta = j.get("delta") or {}
                            delta_type = delta.get("type", "")
                            if delta_type == "text_delta":
                                text = delta.get("text") or ""
                                if text:
                                    yield f'data: {json.dumps({"delta": text})}\n\n'
                            elif delta_type == "input_json_delta":
                                # Accumulate tool arguments JSON
                                idx = j.get("index", _anth_block_idx)
                                if idx in _anth_tool_blocks:
                                    partial = delta.get("partial_json") or ""
                                    _anth_tool_blocks[idx]["arguments"] += partial
                                    # Stream tool arg deltas for doc tools
                                    if partial and _anth_tool_blocks[idx].get("name") in ("create_document", "update_document", "edit_document"):
                                        yield f'data: {json.dumps({"type": "tool_call_delta", "index": idx, "name": _anth_tool_blocks[idx]["name"], "arg_delta": partial})}\n\n'
                        elif evt == "message_start":
                            message_data = j.get("message") or {}
                            reported_model = _reported_model_name(
                                message_data.get("model")
                                if isinstance(message_data, dict)
                                else None
                            )
                            if reported_model:
                                _anth_actual_model = reported_model
                                if not _anth_model_announced:
                                    model_event = _model_actual_event(model, reported_model)
                                    if model_event:
                                        _anth_model_announced = True
                                        yield model_event
                            _u = (
                                message_data.get("usage")
                                if isinstance(message_data, dict)
                                else {}
                            ) or {}
                            if not isinstance(_u, dict):
                                _u = {}
                            if "input_tokens" in _u:
                                _anth_usage_seen = True
                            _anth_input_tokens = _u.get("input_tokens", 0)
                            # Surface prompt-cache effectiveness: cache_read > 0 means the
                            # stable system+tools prefix was served from cache this round.
                            # `P4-22`. Kept, not just logged. The log line was
                            # the only place these two numbers ever went.
                            _anth_cache_read = _u.get("cache_read_input_tokens", 0)
                            _anth_cache_write = _u.get("cache_creation_input_tokens", 0)
                            if _anth_cache_read or _anth_cache_write:
                                logger.info(
                                    "[anthropic-cache] read=%s write=%s fresh_input=%s",
                                    _anth_cache_read, _anth_cache_write, _anth_input_tokens,
                                )
                        elif evt == "message_delta":
                            _u = j.get("usage") or {}
                            if not isinstance(_u, dict):
                                _u = {}
                            if "output_tokens" in _u:
                                _anth_usage_seen = True
                            _anth_output_tokens = _u.get("output_tokens", 0)
                            # `B2941`. Why it stopped, in the words every other
                            # provider's usage event uses (`B2122`).
                            _stop = (j.get("delta") or {}).get("stop_reason")
                            if _stop:
                                _anth_finish_reason = _ANTHROPIC_FINISH.get(_stop, str(_stop))
                        elif evt == "message_stop":
                            # Emit accumulated tool calls in OpenAI-compatible format
                            if _anth_tool_blocks:
                                calls = []
                                for idx in sorted(_anth_tool_blocks):
                                    tb = _anth_tool_blocks[idx]
                                    calls.append({
                                        "id": tb["id"],
                                        "name": tb["name"],
                                        "arguments": tb["arguments"],
                                    })
                                yield f'data: {json.dumps({"type": "tool_calls", "calls": calls})}\n\n'
                            normalized_usage = _normalize_usage_counts(
                                _anth_input_tokens,
                                _anth_output_tokens,
                                _anth_cache_read,
                                _anth_cache_write,
                            )
                            if normalized_usage and _anth_usage_seen:
                                _annotate_usage_model(
                                    normalized_usage,
                                    model,
                                    _anth_actual_model,
                                )
                                if _anth_finish_reason:
                                    normalized_usage["finish_reason"] = _anth_finish_reason
                                yield f'data: {json.dumps({"type": "usage", "data": normalized_usage})}\n\n'
                            yield "data: [DONE]\n\n"
                            return
                        elif evt == "error":
                            err = j.get("error") or {}
                            err_msg = err.get("message", "Unknown error") if isinstance(err, dict) else str(err)
                            status = _provider_stream_error_status(err, default=400)
                            yield f'event: error\ndata: {json.dumps({"error": err_msg, "status": status})}\n\n'
                            return
                    except json.JSONDecodeError:
                        continue
                yield "data: [DONE]\n\n"
        except (httpx.ConnectError, httpx.ConnectTimeout) as e:
            _cooled = _mark_host_dead(target_url)
            _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
            logger.warning(f"Anthropic stream connect to {target_url} failed: {e}{_tail}")
            yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
        except httpx.ReadTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
        except httpx.PoolTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Connection pool timeout", "status": 504})}\n\n'
        except httpx.WriteTimeout:
            yield f'event: error\ndata: {json.dumps({"error": "Upstream timeout", "status": 504, "fallback_eligible": False})}\n\n'
        except httpx.ProtocolError:
            yield f'event: error\ndata: {json.dumps({"error": "Upstream protocol error", "status": 502, "fallback_eligible": False})}\n\n'
        except httpx.NetworkError:
            yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502, "fallback_eligible": False})}\n\n'
        except Exception as e:
            logger.error(f"Anthropic stream error: {e}")
            yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502, "fallback_eligible": False})}\n\n'
        return

    # ── OpenAI-compatible streaming ──
    # Keep regular Chat and providers with their own framing unchanged.
    # An Agent can execute tools, so its response must be structurally intact.
    from src import agent_runs
    from src.agent_stops import ProviderStreamStop
    _active = agent_runs.draining_run(session_id) if session_id else None
    _agent_stream = bool(_active and _active.steerable)
    _evidence = _active.timeline if _agent_stream else None
    if _evidence:
        await _evidence.payload(payload)
    # Accumulate native tool_calls across streaming chunks
    _tc_acc: Dict[int, Dict] = {}  # index -> {id, name, arguments}
    _tc_last_idx = [-1]  # most-recently-touched slot, for providers that omit `index`
    # For thinking models: prepend <think> to first content delta so frontend
    # can detect thinking-in-progress (some models output </think> but no <think>)
    _thinking_model = _supports_thinking(model)
    _first_content_sent = False
    _in_think_tag = False        # True while consuming <think>…</think> content
    _think_open_stripped = False  # opening <think> tag already removed
    _harmony_router = _HarmonyStreamRouter()
    _harmony_active = False       # sticky: gpt-oss harmony <|channel|> stream detected
    _actual_model = ""
    _actual_model_announced = False
    _finish_reason = None   # `B2122`

    # Track only object boundaries across fragments. A second root object in
    # one native call can never repair the first one. Reject that stream now
    # even when the model never sends a finish marker. Never trim valid JSON.
    _arg_states = {}

    def _one_object(index, fragment):
        depth, quoted, escaped, complete = _arg_states.get(index, (0, False, False, False))
        for ch in fragment:
            if escaped:
                escaped = False
            elif quoted and ch == "\\":
                escaped = True
            elif quoted:
                quoted = ch != '"'
            elif ch.isspace():
                continue
            elif complete or (depth == 0 and ch != "{"):
                return False
            elif ch == '"':
                quoted = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                complete = depth == 0
        _arg_states[index] = depth, quoted, escaped, complete
        return True

    def _valid_call_parts(parts):
        """Validate the entire batch before accumulating even a name."""
        if parts is None:
            return True
        if not isinstance(parts, list):
            return False
        for part in parts:
            if not isinstance(part, dict) or part.get("type") not in (None, "function"):
                return False
            idx = part.get("index")
            if idx is not None and (type(idx) is not int or idx < 0):
                return False
            fn = part.get("function")
            if not isinstance(fn, dict):
                return False
            for field in (part.get("id"), fn.get("name"), fn.get("arguments")):
                if field is not None and not isinstance(field, str):
                    return False
        return True

    def _emit_tool_calls():
        """Build the tool_calls event string if any were accumulated."""
        if not _tc_acc:
            return None
        calls = [_tc_acc[i] for i in sorted(_tc_acc)]
        if _agent_stream:
            for call in calls:
                try:
                    args = json.loads(call["arguments"] or "{}")
                except (TypeError, ValueError, RecursionError):
                    return ProviderStreamStop("invalid_tool_proposal")
                if not call["name"] or not isinstance(args, dict):
                    return ProviderStreamStop("invalid_tool_proposal")
        return f'data: {json.dumps({"type": "tool_calls", "calls": calls})}\n\n'

    def _format_routed_content(parts: List[Tuple[str, bool]]) -> List[str]:
        nonlocal _first_content_sent
        events = []
        for part, is_thinking in parts:
            if is_thinking:
                events.append(_stream_delta_event(part, thinking=True))
                continue
            # Some thinking backends start normal content with a stray closing
            # tag. Repair only that shape; do not wrap every first token for
            # model families like MiniMax, which often stream ordinary answers.
            if _thinking_model and not _first_content_sent and part.lstrip().lower().startswith("</think"):
                part = "<think>" + part
            _first_content_sent = True
            events.append(_stream_delta_event(part))
        return events

    try:
        client = _client_for(target_url)
        h = await apply_kimi_code_headers_async(client, h, target_url)
        async with client.stream('POST', target_url, json=payload, headers=h, timeout=stream_timeout) as r:
            _clear_host_dead(target_url)
            if r.status_code == 200:
                _clear_unloadable(target_url, model)   # `B2580`: it answered, so it loaded
            if r.status_code != 200:
                raw = (await r.aread()).decode(errors="replace")
                if _learn_refused_field(target_url, model, r.status_code, raw, payload):
                    await _capture_run_config_async(temperature, max_tokens, session_id, tools=tools, url=url,
                                                    model=model, explicit_params=explicit_params, resent=True)
                    async for _chunk in _again_without_what_was_refused():
                        yield _chunk
                    return
                if raised_from and _room_refused(target_url, model, r.status_code, raw, payload, raised_from):
                    _room = _sent_length(payload)
                    await _capture_run_config_async(temperature, _room, session_id, tools=tools, url=url,
                                                    model=model, explicit_params=explicit_params, resent=True)
                    async for _chunk in _again_without_what_was_refused(max_tokens=_room, raised_from=None):
                        yield _chunk
                    return
                _note_unloadable(target_url, model, r.status_code, raw)
                # `B1029`. A length refusal stating what the server can serve:
                # once more, asking for that, and nothing else about the request
                # changed. No floor is passed down, so it is asked once.
                if max_tokens_floor is not None:   # `B1089`: and kept
                    _remember_stated_window(r.status_code, raw, url, model,
                                            _prompt_chars(payload.get("messages"), tools))
                _servable = (servable_max_tokens(r.status_code, raw, max_tokens)
                             if max_tokens_floor is not None else None)
                if _servable is not None:
                    logger.info("[llm] %s refused max_tokens=%s; it can serve %s — sending again",
                                _host_key(target_url), max_tokens, _servable)
                    await _capture_run_config_async(temperature, _servable, session_id, url=url,
                                                    model=model, explicit_params=explicit_params,
                                                    resent=True)
                    async for _chunk in _stream_llm_inner(
                        url, model, messages, temperature=temperature, max_tokens=_servable,
                        headers=headers, timeout=timeout, prompt_type=prompt_type, tools=tools,
                        session_id=session_id, tool_choice_none=tool_choice_none,
                        explicit_params=explicit_params,
                    ):
                        yield _chunk
                    return
                # `B1750`: OpenAI says this model answers only at /v1/responses.
                if _openai_responses.learn_from_refusal(target_url, model, r.status_code, raw):
                    logger.info("[llm] %s serves %s only via /v1/responses — sending there",
                                _host_key(target_url), model)
                    async for _chunk in _stream_llm_inner(
                        url, model, messages, temperature=temperature, max_tokens=max_tokens,
                        headers=headers, timeout=timeout, prompt_type=prompt_type, tools=tools,
                        session_id=session_id, tool_choice_none=tool_choice_none,
                        explicit_params=explicit_params, reasoning_level=reasoning_level,
                    ):
                        yield _chunk
                    return
                friendly = _format_upstream_error(r.status_code, raw, target_url, model=model)
                yield f'event: error\ndata: {json.dumps({"status": r.status_code, "text": friendly, "raw": raw[:500]})}\n\n'
                return

            async for line in r.aiter_lines():
                if not line:
                    continue

                # SSE allows "data:value" with no space after the colon; gating
                # on "data: " silently dropped content + usage from providers
                # that omit it.
                if line.startswith("data:"):
                    data = line[5:].strip()
                    if data == "[DONE]":
                        for event in _format_routed_content(_harmony_router.flush()):
                            yield event
                        tc_event = _emit_tool_calls()
                        if tc_event:
                            yield tc_event
                        yield "data: [DONE]\n\n"
                        return

                    try:
                        if data.strip():
                            if _evidence:
                                _evidence.counts["provider_frames"] += 1
                            if data.startswith("{"):
                                try:
                                    j = json.loads(data)
                                except (json.JSONDecodeError, RecursionError):
                                    if _agent_stream:
                                        yield ProviderStreamStop("malformed_provider_frame")
                                        return
                                    raise
                                if j.get("error"):
                                    if _agent_stream and _tc_acc:
                                        yield ProviderStreamStop("provider_transport_error")
                                        return
                                    err = j.get("error")
                                    status = _provider_stream_error_status(err, default=400)
                                    text = err.get("message") if isinstance(err, dict) else str(err)
                                    yield f'event: error\ndata: {json.dumps({"error": text or "Upstream request failed", "status": status})}\n\n'
                                    return
                                chunk_model = j.get("model")
                                if isinstance(chunk_model, str) and chunk_model.strip():
                                    _actual_model = chunk_model.strip()
                                    if (
                                        not _actual_model_announced
                                        and not _same_model_identity(_actual_model, model)
                                    ):
                                        _actual_model_announced = True
                                        yield f'data: {json.dumps({"type": "model_actual", "requested_model": model, "model": _actual_model})}\n\n'
                                # Usage chunk (from stream_options)
                                _choices = j.get("choices") or []
                                _delta0 = _choices[0].get("delta") if (_choices and _choices[0] is not None) else None
                                # `B2122`. Why the server stopped this request
                                # ("stop", "length", "tool_calls"), kept for the
                                # usage event: a round cut at the token limit
                                # and a round that finished read the same in the
                                # text and are different continuations.
                                if _choices and isinstance(_choices[0], dict) and _choices[0].get("finish_reason"):
                                    _finish_reason = str(_choices[0]["finish_reason"])
                                    if _evidence:
                                        _evidence.provider_finish(_finish_reason)
                                if _evidence and isinstance(_delta0, dict) and isinstance(_delta0.get("tool_calls"), list):
                                    _evidence.counts["native_parts"] += len(_delta0["tool_calls"])
                                if _agent_stream and isinstance(_delta0, dict):
                                    if not _valid_call_parts(_delta0.get("tool_calls")):
                                        yield ProviderStreamStop("invalid_tool_proposal")
                                        return
                                if (_agent_stream and _finish_reason in ("length", "content_filter")
                                        and (_tc_acc or (isinstance(_delta0, dict) and _delta0.get("tool_calls")))):
                                    yield ProviderStreamStop("invalid_tool_proposal")
                                    return
                                # Capture usage whenever the chunk carries it and
                                # the delta has no actual output. Some gateways /
                                # local servers attach usage to the FINAL delta,
                                # which also carries role/finish_reason (so it is
                                # not exactly None/{}/{"content": None}); gating on
                                # those exact shapes discarded their token counts.
                                _delta_has_output = isinstance(_delta0, dict) and (
                                    _delta0.get("content")
                                    or _delta0.get("reasoning_content")
                                    or _delta0.get("reasoning")
                                    or _delta0.get("thinking")
                                    or _delta0.get("tool_calls")
                                )
                                u = j.get("usage")
                                _has_genuine_usage = (
                                    isinstance(u, dict)
                                    and (
                                        "prompt_tokens" in u
                                        or "completion_tokens" in u
                                    )
                                )
                                if _has_genuine_usage and not _delta_has_output:
                                    _usage_data = _normalize_usage_counts(
                                        u.get("prompt_tokens", 0),
                                        u.get("completion_tokens", 0),
                                    )
                                    if _usage_data is None:
                                        continue
                                    # `B2122`. How much of the prompt the server
                                    # read from its cache instead of evaluating:
                                    # OpenAI-style `prompt_tokens_details`, or
                                    # llama.cpp's `timings.cache_n` below. A
                                    # SUBSET of `input_tokens`, so it is kept
                                    # under its own key and never in the
                                    # Anthropic-style cache counters, which cost
                                    # accounting reads as outside the input.
                                    _ptd = u.get("prompt_tokens_details")
                                    if isinstance(_ptd, dict):
                                        _cached = _ptd.get("cached_tokens")
                                        if isinstance(_cached, int) and not isinstance(_cached, bool) and _cached > 0:
                                            _usage_data["prompt_cached_tokens"] = _cached
                                    if _finish_reason:
                                        _usage_data["finish_reason"] = _finish_reason
                                    # llama.cpp puts a `timings` block alongside `usage` with the
                                    # TRUE generation speed (predicted_per_second) — pure decode,
                                    # excluding prefill/network. Pass it through so the UI shows the
                                    # real gen t/s instead of recomputing tokens/wall-clock (which
                                    # includes prefill and reads ~20-40% low). Prefill speed too.
                                    _tm = j.get("timings")
                                    if isinstance(_tm, dict):
                                        if _tm.get("predicted_per_second"):
                                            _usage_data["gen_tps"] = round(_tm["predicted_per_second"], 2)
                                        if _tm.get("prompt_per_second"):
                                            _usage_data["prefill_tps"] = round(_tm["prompt_per_second"], 2)
                                        # `P4-14`. The two rates above are
                                        # quotients; these are the figures they
                                        # are quotients OF, and until now they
                                        # were read off the same dict and
                                        # dropped. Keeping only the quotient
                                        # means nothing downstream can separate
                                        # prefill from decode *in time* — a
                                        # 40ms prefill and a 4s one produce the
                                        # same card at the same 78 t/s — and
                                        # nothing can divide a reported rate
                                        # back out to check it.
                                        #
                                        # Present exactly when the backend
                                        # measured them, absent otherwise. A
                                        # zero here would read as an
                                        # instantaneous prefill rather than as
                                        # a backend that does not report one,
                                        # which is the contract `P4-22` set for
                                        # the prompt-cache counters.
                                        for _src, _dst in (
                                            ("prompt_ms", "prefill_ms"),
                                            ("predicted_ms", "decode_ms"),
                                        ):
                                            _v = _tm.get(_src)
                                            if isinstance(_v, (int, float)) and not isinstance(_v, bool) and _v > 0:
                                                _usage_data[_dst] = round(float(_v), 2)
                                        for _src, _dst in (
                                            ("prompt_n", "prefill_tokens"),
                                            ("predicted_n", "decode_tokens"),
                                            ("cache_n", "prompt_cached_tokens"),   # `B2122`
                                        ):
                                            _v = _tm.get(_src)
                                            if isinstance(_v, int) and not isinstance(_v, bool) and _v > 0:
                                                _usage_data[_dst] = _v
                                    if _actual_model:
                                        _usage_data["model"] = _actual_model
                                        if not _same_model_identity(_actual_model, model):
                                            _usage_data["requested_model"] = model
                                    yield f'data: {json.dumps({"type": "usage", "data": _usage_data})}\n\n'
                                elif "choices" in j:
                                    _c0 = (j["choices"] or [None])[0]
                                    if _c0 is None:
                                        continue
                                    delta = _c0.get("delta") or {}
                                    if isinstance(delta, dict):
                                        # Text content
                                        # Reasoning tokens (VLLM --reasoning-parser, e.g. Qwen3/DeepSeek-R1, Nemotron). vLLM 0.20.2 / NIM emit the field as `reasoning`; older builds use `reasoning_content`. Some OpenAI-compatible Ollama builds use `thinking`.
                                        reasoning = delta.get("reasoning_content") or delta.get("reasoning") or delta.get("thinking") or ""
                                        content = delta.get("content") or ""
                                        # Mistral structured content: content is a list of typed blocks
                                        # ({"type": "thinking", ...}, {"type": "text", ...}). Split into
                                        # reasoning + text so thinking streams into the thinking panel.
                                        if isinstance(content, list):
                                            text_part, thinking_part = _normalize_mistral_content(content)
                                            if thinking_part:
                                                reasoning = (reasoning + thinking_part) if reasoning else thinking_part
                                            content = text_part
                                        if reasoning:
                                            _degenerate = degenerate_guard.check(reasoning)
                                            if _degenerate:
                                                yield _degenerate
                                                return
                                            yield _stream_delta_event(reasoning, thinking=True)
                                        if content:
                                            content = _strip_visible_chat_template_artifacts(content)
                                            if not content:
                                                continue
                                            _degenerate = degenerate_guard.check(content)
                                            if _degenerate:
                                                yield _degenerate
                                                return
                                            content = re.sub(r"<mm:think(\s+[^>]*)?>", r"<think\1>", content, flags=re.IGNORECASE)
                                            content = re.sub(r"</mm:think>", "</think>", content, flags=re.IGNORECASE)
                                            stripped = content.lstrip()
                                            # gpt-oss harmony format (<|channel|>analysis/final): route via the harmony
                                            # stream router. Sticky once the first marker appears — distinct from the
                                            # <think> path below (handled in the else, preserving #2588 behaviour).
                                            if _harmony_active or "<|" in content:
                                                _harmony_active = True
                                                for event in _format_routed_content(_harmony_router.feed(content)):
                                                    yield event
                                            else:
                                                # Auto-detect <think>…</think> in content stream.
                                                # Covers Qwen3-derived models (Qwopus, QwQ forks) whose
                                                # names don't match _THINKING_MODEL_PATTERNS but still
                                                # emit literal <think> markup via llama.cpp --jinja.
                                                if not _first_content_sent and not _thinking_model and not _in_think_tag and stripped.lower().startswith("<think"):
                                                    _thinking_model = True
                                                    _in_think_tag = True
                                                if _in_think_tag:
                                                    close_idx = content.lower().find("</think>")
                                                    if close_idx != -1:
                                                        # Split: up-to-</think> → thinking, remainder → content
                                                        think_part = content[:close_idx]
                                                        if not _think_open_stripped:
                                                            # Strip the opening <think[...] > from the first chunk.
                                                            # Use a dedicated flag — _first_content_sent stays False
                                                            # throughout the think block, so it must not be reused.
                                                            tag_end = think_part.lower().find(">")
                                                            if tag_end != -1:
                                                                think_part = think_part[tag_end + 1:]
                                                            _think_open_stripped = True
                                                        regular_part = content[close_idx + len("</think>"):]
                                                        _in_think_tag = False
                                                        if think_part:
                                                            yield f'data: {json.dumps({"delta": think_part, "thinking": True})}\n\n'
                                                        if regular_part:
                                                            _first_content_sent = True
                                                            yield f'data: {json.dumps({"delta": regular_part})}\n\n'
                                                    else:
                                                        # Still inside <think>: route to thinking channel
                                                        if not _think_open_stripped:
                                                            # Strip the opening <think[...] > tag (first chunk only)
                                                            tag_end = stripped.lower().find(">")
                                                            if tag_end != -1:
                                                                content = stripped[tag_end + 1:]
                                                            _think_open_stripped = True
                                                        if content:
                                                            yield f'data: {json.dumps({"delta": content, "thinking": True})}\n\n'
                                                else:
                                                    # Some thinking backends start normal content with a
                                                    # stray closing tag. Repair only that shape; do not
                                                    # wrap every first token for model families like
                                                    # MiniMax, which often stream ordinary answers.
                                                    if _thinking_model and not _first_content_sent and stripped.lower().startswith("</think"):
                                                        content = "<think>" + content
                                                    _first_content_sent = True
                                                    yield f'data: {json.dumps({"delta": content})}\n\n'
                                        # Native tool calls — accumulate across chunks
                                        for tc in delta.get("tool_calls") or []:
                                            if tc is None:
                                                continue
                                            func = tc.get("function") or {}
                                            raw_idx = tc.get("index")
                                            if raw_idx is None:
                                                # Gemini's OpenAI-compat layer omits `index` on
                                                # parallel tool calls (every delta arrives as
                                                # index=None) and sends each call complete in one
                                                # delta. Without this, all parallel calls collide
                                                # into slot 0 — later calls overwrite the first's
                                                # name and CORRUPT its arguments by concatenation,
                                                # so only one malformed call survives and the
                                                # follow-up round 400s. A function name marks the
                                                # start of a new call → allocate a fresh slot;
                                                # an arg-only continuation attaches to the last.
                                                if func.get("name") or _tc_last_idx[0] < 0:
                                                    # Next free slot ABOVE any existing key (not
                                                    # len()), so a provider mixing integer indices
                                                    # with index=None can never collide.
                                                    idx = max(_tc_acc, default=-1) + 1
                                                else:
                                                    idx = _tc_last_idx[0]
                                            else:
                                                idx = raw_idx
                                            if _agent_stream and not _one_object(idx, func.get("arguments") or ""):
                                                yield ProviderStreamStop("invalid_tool_proposal")
                                                return
                                            _tc_last_idx[0] = idx
                                            if idx not in _tc_acc:
                                                _tc_acc[idx] = {"id": "", "name": "", "arguments": ""}
                                            if tc.get("id"):
                                                _tc_acc[idx]["id"] = tc["id"]
                                            # Gemini 3 returns an opaque thought_signature in
                                            # extra_content on the function-call delta. It MUST be
                                            # echoed back on the assistant tool_call next round or the
                                            # follow-up request 400s ("Function call is missing a
                                            # thought_signature"). Preserve it verbatim; other
                                            # providers never send it, so this is a no-op for them.
                                            if tc.get("extra_content"):
                                                _tc_acc[idx]["extra_content"] = tc["extra_content"]
                                            if func.get("name"):
                                                # Map harmony aliases back to real
                                                # tool names before anything
                                                # downstream sees them.
                                                _tc_acc[idx]["name"] = _unalias_harmony_tool_name(func["name"], model)
                                            if "arguments" in func:
                                                # Guard against a null arguments delta: `func` can be
                                                # {"arguments": None} (JSON null), and a raw `+= None`
                                                # raises TypeError that the broad except swallows,
                                                # silently dropping the rest of the chunk. Matches the
                                                # Anthropic accumulator (`partial = ... or ""`) above.
                                                _tc_acc[idx]["arguments"] += func["arguments"] or ""
                                                # Stream tool arg deltas for doc tools
                                                if func["arguments"] and _tc_acc[idx].get("name") in ("create_document", "update_document", "edit_document"):
                                                    yield f'data: {json.dumps({"type": "tool_call_delta", "index": idx, "name": _tc_acc[idx]["name"], "arg_delta": func["arguments"]})}\n\n'
                                elif "text" in j:
                                    if j["text"]:
                                        for event in _format_routed_content(_harmony_router.feed(j["text"])):
                                            yield event
                            else:
                                if data.strip():
                                    for event in _format_routed_content(_harmony_router.feed(data)):
                                        yield event
                    except Exception as e:
                        if _agent_stream:
                            yield ProviderStreamStop("malformed_provider_frame")
                            return
                        logger.error(f"Error parsing stream data: {e}")
                        continue

            # A number of servers omit [DONE] after finish_reason. Either
            # marker confirms an end. A bare EOF cannot confirm a tool call.
            if _agent_stream and not _finish_reason:
                yield ProviderStreamStop("incomplete_provider_stream")
                return
            # End of stream (no explicit [DONE] received)
            for event in _format_routed_content(_harmony_router.flush()):
                yield event
            tc_event = _emit_tool_calls()
            if tc_event:
                yield tc_event
            yield "data: [DONE]\n\n"

    except (httpx.ConnectError, httpx.ConnectTimeout) as e:
        _cooled = _mark_host_dead(target_url)
        _tail = f" — host cooled for {DEAD_HOST_COOLDOWN:.0f}s" if _cooled else " — transient, will retry"
        logger.warning(f"Stream connect to {target_url} failed: {e}{_tail}")
        yield f'event: error\ndata: {json.dumps({"error": f"Cannot reach {_host_key(target_url)}", "status": 503})}\n\n'
    except httpx.ReadTimeout:
        if _agent_stream and _tc_acc:
            # The adapter buffers native deltas until the call is complete.
            # Zero visible tokens does not mean an attempt never started.
            yield ProviderStreamStop("provider_transport_error")
            return
        yield f'event: error\ndata: {json.dumps({"error": "Read timeout", "status": 504})}\n\n'
    except httpx.PoolTimeout:
        yield f'event: error\ndata: {json.dumps({"error": "Connection pool timeout", "status": 504})}\n\n'
    except httpx.WriteTimeout:
        yield f'event: error\ndata: {json.dumps({"error": "Upstream timeout", "status": 504, "fallback_eligible": False})}\n\n'
    except httpx.ProtocolError:
        if _agent_stream:
            yield ProviderStreamStop("provider_transport_error")
            return
        yield f'event: error\ndata: {json.dumps({"error": "Upstream protocol error", "status": 502, "fallback_eligible": False})}\n\n'
    except httpx.NetworkError:
        if _agent_stream:
            yield ProviderStreamStop("provider_transport_error")
            return
        yield f'event: error\ndata: {json.dumps({"error": "Network error", "status": 502, "fallback_eligible": False})}\n\n'
    except Exception as e:
        logger.error(f"Stream error: {e}")
        yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 502, "fallback_eligible": False})}\n\n'


def _summarize_stream_error(err_chunk: Optional[str]) -> str:
    """Pull a short human reason out of an `event: error` SSE chunk for the
    fallback notice. Returns a generic message if it can't be parsed."""
    if not err_chunk:
        return "primary model failed"
    try:
        for line in err_chunk.split("\n"):
            if line.startswith("data: "):
                j = json.loads(line[6:])
                txt = j.get("text") or j.get("error") or ""
                status = j.get("status")
                msg = (f"HTTP {status}: " if status else "") + str(txt)
                return msg[:200].strip() or "primary model failed"
    except Exception:
        pass
    return "primary model failed"


def _stream_error_status(err_chunk: Optional[str]) -> Optional[int]:
    """Return the integer status from an SSE error chunk when present."""

    if not err_chunk:
        return None
    try:
        for line in err_chunk.split("\n"):
            if not line.startswith("data: "):
                continue
            status = json.loads(line[6:]).get("status")
            return _normalize_http_status(status)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return None


def _stream_error_fallback_override(err_chunk: Optional[str]) -> Optional[bool]:
    """Return an adapter's explicit eligibility decision when present."""

    if not err_chunk:
        return None
    try:
        for line in err_chunk.split("\n"):
            if not line.startswith("data: "):
                continue
            value = json.loads(line[6:]).get("fallback_eligible")
            return value if isinstance(value, bool) else None
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return None


class RequestCapacityError(RuntimeError):
    """A local preparation failure. Changing routes would change the user's choice."""
    code = "request_capacity"
    status_code = 413
    fallback_eligible = False

    def __init__(self):
        from src.agent_stops import GENERATION_STOPS
        super().__init__(GENERATION_STOPS[self.code])


def _request_factory_error_chunk(error: Exception, status: Optional[int]) -> str:
    """Convert route-request preparation failures into a safe SSE error."""

    wire_status = status if status is not None else 500
    payload = {
        "error": f"Model request preparation failed (HTTP {wire_status})",
        "status": wire_status,
    }
    override = getattr(error, "fallback_eligible", None)
    if isinstance(override, bool):
        payload["fallback_eligible"] = override
    elif status is None:
        # An unclassified internal/configuration failure must never become an
        # availability fallback merely because its safe wire status is 500.
        payload["fallback_eligible"] = False
    return f'event: error\ndata: {json.dumps(payload)}\n\n'


# Symbolic-only rate-limit statuses providers emit without a numeric code.
# RESOURCE_EXHAUSTED is the gRPC/Google symbol for 429; the other two appear
# in OpenAI-compatible proxies. Any other symbolic status still fails closed.
_SYMBOLIC_RATE_LIMIT_STATUSES = frozenset({
    "RATE_LIMITED",
    "RATE_LIMIT_EXCEEDED",
    "RESOURCE_EXHAUSTED",
})


def _provider_stream_error_status(error, *, default: int = 400) -> int:
    """Classify structured provider stream errors without making them eligible by default.

    Some streaming APIs report an HTTP 200 handshake and put the real failure
    in a later event. Unknown application errors are request failures, not
    availability evidence; only explicit transient/server markers become 5xx
    or rate-limit statuses.
    """

    if isinstance(error, dict):
        # A structured numeric status is authoritative. Text heuristics are
        # only a fallback for providers that omit it.
        saw_explicit_status = False
        symbolic_rate_limited = False
        for key in ("status", "status_code", "http_status", "code"):
            if key not in error:
                continue
            value = error.get(key)
            if value is None:
                continue
            # Google-style errors use a symbolic ``status`` together with a
            # numeric HTTP ``code``.  A symbolic ``code`` remains part of the
            # marker heuristics below; it is not itself an explicit status.
            if key != "code":
                saw_explicit_status = True
            if (
                key == "status"
                and isinstance(value, str)
                and value.strip().upper() in _SYMBOLIC_RATE_LIMIT_STATUSES
            ):
                # Only availability evidence when no numeric status follows:
                # a payload pairing a symbolic status with e.g. code=401 must
                # surface the numeric truth, not advance fallback.
                symbolic_rate_limited = True
                continue
            status = _normalize_http_status(value)
            if status is not None:
                return status
        if symbolic_rate_limited:
            return 429
        if saw_explicit_status:
            return default
        marker = " ".join(str(error.get(key) or "") for key in ("type", "code", "message")).lower()
    else:
        marker = str(error or "").lower()

    if "insufficient_quota" in marker or "billing" in marker:
        return 402
    if any(token in marker for token in ("authentication", "unauthorized", "invalid api key", "invalid_api_key")):
        return 401
    if any(token in marker for token in ("permission", "forbidden")):
        return 403
    if any(token in marker for token in ("not_found", "not found", "unknown model")):
        return 404
    if any(token in marker for token in ("invalid_request", "invalid request", "unsupported", "malformed", "bad request")):
        return 400
    if any(token in marker for token in ("rate_limit", "rate limit", "too many requests")):
        return 429
    if any(token in marker for token in ("overloaded", "over capacity")):
        return 529
    if any(token in marker for token in ("timeout", "timed out")):
        return 504
    if any(token in marker for token in ("api_error", "server_error", "server error", "internal error", "temporarily unavailable")):
        return 500

    return default


def _failure_chain(failures) -> list:
    """The candidates that were tried and what each one said (`P4-05`).

    One shape, built once. It was inlined at the single site that reported a
    successful fallback, which is why the terminal "everything failed" error —
    the case where knowing what was tried matters most — carried nothing.

    `reason` is dropped on purpose: it is a sentence about the *first* failure
    and the chain is a list of statuses. The card that renders this shows
    `gpt-4o ✗502 → claude ✗429 → llama ✓`, and a sentence per hop would be a
    paragraph where a glance is wanted.
    """
    return [
        {
            "candidate_index": failure.get("candidate_index"),
            "model": failure.get("model"),
            "status": failure.get("status"),
        }
        for failure in (failures or [])
        if isinstance(failure, dict)
    ]


async def stream_llm_with_fallback(candidates, messages, **kwargs):
    """Wrap stream_llm with an ordered fallback chain.

    `candidates` is a list of (url, model, headers). Each is tried in order,
    but only retried on an eligible *pre-content* failure. Callers can restrict
    errors with ``fallback_statuses`` and disable empty-completion switching
    with ``fallback_on_empty=False``. Omitting both preserves the generic
    fallback behavior for non-foreground call sites.
    Metadata is held until substantive output commits the candidate.
    Once a candidate has emitted real output we never switch (that would
    duplicate streamed tokens); a later error from that candidate passes
    through unchanged. The dead-host cooldown in stream_llm makes repeat
    attempts at an offline primary effectively instant.

    Yields the same SSE chunk protocol as stream_llm.
    """
    from src.agent_stops import ProviderStreamStop
    fallback_statuses = kwargs.pop("fallback_statuses", None)
    fallback_on_empty = bool(kwargs.pop("fallback_on_empty", True))
    candidate_request_factory = kwargs.pop("candidate_request_factory", None)
    candidate_route_descriptors = kwargs.pop("candidate_route_descriptors", None)
    eligible_statuses = None if fallback_statuses is None else frozenset(fallback_statuses)

    raw_candidates = list(candidates or [])
    if not raw_candidates or not _candidate_is_configured(raw_candidates[0]):
        yield f'event: error\ndata: {json.dumps({"error": "Selected model endpoint is not configured", "status": 400, "fallback_eligible": False})}\n\n'
        return
    cands, route_descriptors = _dedupe_model_candidates_with_descriptors(
        raw_candidates,
        candidate_route_descriptors,
    )

    primary_model = cands[0][1]
    primary_route = route_descriptors[0]
    last_error = None
    failures = []
    for i, (url, model, headers) in enumerate(cands):
        is_last = (i == len(cands) - 1)
        emitted = False
        retried = False
        pending_metadata = []
        candidate_messages = messages
        candidate_kwargs = kwargs
        if candidate_request_factory is not None:
            try:
                request = candidate_request_factory(i, url, model, headers) or {}
                if hasattr(request, "__await__"):
                    request = await request
                candidate_messages = request.get("messages", messages)
                candidate_kwargs = {**kwargs, **(request.get("kwargs") or {})}
            except Exception as error:
                status = _nonstream_error_status(error)
                eligibility_override = getattr(error, "fallback_eligible", None)
                eligible = (
                    True
                    if eligible_statuses is None
                    else (
                        eligibility_override
                        if isinstance(eligibility_override, bool)
                        else status in eligible_statuses
                    )
                )
                # A local refusal must not become an automatic model switch,
                # even for callers that retry every provider failure.
                if isinstance(error, RequestCapacityError):
                    from src.agent_stops import ProviderStreamStop
                    yield ProviderStreamStop(error.code)
                    return
                error_chunk = _request_factory_error_chunk(error, status)
                if not is_last and eligible:
                    last_error = error_chunk
                    failures.append({
                        "candidate_index": i,
                        "model": model,
                        "status": status,
                        "reason": _summarize_stream_error(error_chunk),
                    })
                    tag = "primary" if i == 0 else "candidate"
                    logger.warning(
                        "[fallback] %s %s request preparation failed with "
                        "eligible status %s; trying next",
                        tag,
                        model,
                        status,
                    )
                    continue
                yield error_chunk
                return
        candidate_stream = stream_llm(
            url,
            model,
            candidate_messages,
            headers=headers,
            **candidate_kwargs,
        )
        try:
            async for chunk in candidate_stream:
                if isinstance(chunk, ProviderStreamStop):
                    # A malformed or interrupted Agent response must not be
                    # replayed against another candidate even before text.
                    yield chunk
                    return
                if chunk.startswith("event: error"):
                    status = _stream_error_status(chunk)
                    eligibility_override = _stream_error_fallback_override(chunk)
                    eligible = (
                        True
                        if eligible_statuses is None
                        else (
                            eligibility_override
                            if eligibility_override is not None
                            else status in eligible_statuses
                        )
                    )
                    if not emitted and not is_last and eligible:
                        # Pre-content failure with fallbacks left — swallow and
                        # move to the next candidate.
                        last_error = chunk
                        failures.append({
                            "candidate_index": i,
                            "model": model,
                            "status": status,
                            "reason": _summarize_stream_error(chunk),
                        })
                        retried = True
                        if i == 0:
                            logger.warning(f"[fallback] primary {model} failed before output; trying fallback")
                        else:
                            logger.warning(f"[fallback] candidate {model} failed; trying next")
                        break
                    if not emitted:
                        # A last-candidate error is already the clearest terminal
                        # result; do not append an empty-completion error as well.
                        yield chunk
                        return
                    yield chunk
                    continue

                event_data = {}
                is_done = chunk.startswith("data: [DONE]")
                if chunk.startswith("data: ") and not is_done:
                    try:
                        event_data = json.loads(chunk[6:])
                    except Exception:
                        pass

                delta = event_data.get("delta")
                event_type = event_data.get("type")
                substantive = (
                    isinstance(delta, str) and bool(delta.strip())
                ) or (
                    event_type == "tool_calls"
                    and bool(event_data.get("calls"))
                )

                if substantive and not emitted:
                    # First real output from a NON-primary candidate: tell the client
                    # the selected model failed and another answered. Without this the
                    # fallback is invisible — a misconfigured provider looks like it
                    # works because the reply is shown under the originally selected
                    # model's name (e.g. a Bedrock/Claude endpoint that 400s every
                    # request but appears fine because another model silently answered).
                    if i > 0:
                        primary_reason = (
                            failures[0]["reason"]
                            if failures
                            else _summarize_stream_error(last_error)
                        )
                        yield ('data: ' + json.dumps({
                            "type": "fallback",
                            "selected_model": primary_model,
                            "answered_by": model,
                            "selected_endpoint_id": primary_route.get("endpoint_id"),
                            "selected_endpoint_label": primary_route.get("endpoint_label"),
                            "selected_endpoint_cost_tracked": primary_route.get("endpoint_cost_tracked"),
                            "answered_by_endpoint_id": route_descriptors[i].get("endpoint_id"),
                            "answered_by_endpoint_label": route_descriptors[i].get("endpoint_label"),
                            "answered_by_endpoint_cost_tracked": route_descriptors[i].get("endpoint_cost_tracked"),
                            "candidate_index": i,
                            "reason": primary_reason,
                            "failures": _failure_chain(failures),
                        }) + '\n\n')
                    # Metadata must not commit a candidate. Once real output arrives,
                    # flush it after any fallback notice and before the output itself.
                    for metadata_chunk in pending_metadata:
                        yield metadata_chunk
                    pending_metadata.clear()
                    emitted = True

                if substantive or emitted:
                    yield chunk
                elif not is_done:
                    pending_metadata.append(chunk)
        finally:
            close_candidate = getattr(candidate_stream, "aclose", None)
            if callable(close_candidate):
                try:
                    await close_candidate()
                except Exception as close_error:
                    logger.warning(
                        "[fallback] failed to close candidate %s stream: %s",
                        model,
                        type(close_error).__name__,
                    )

        if emitted:
            return
        if retried:
            continue
        if not is_last and fallback_on_empty:
            last_error = f'event: error\ndata: {json.dumps({"error": f"Model {model} returned no substantive output", "status": 502})}\n\n'
            failures.append({
                "candidate_index": i,
                "model": model,
                "status": 502,
                "reason": _summarize_stream_error(last_error),
            })
            tag = "primary" if i == 0 else "candidate"
            logger.warning(f"[fallback] {tag} {model} returned no substantive output; trying next")
            continue
        if not is_last:
            yield f'event: error\ndata: {json.dumps({"error": f"Model {model} returned no substantive output", "status": 502})}\n\n'
            return
        # `P4-05`. The chain rides the terminal error too. It was attached only
        # when a *later* candidate answered, so the one case where the reader
        # most needs to know what was tried — everything failed — was the one
        # case that reported a single status and nothing else.
        yield ('event: error\ndata: ' + json.dumps({
            "error": "All model candidates returned no substantive output",
            "status": 502,
            "failures": _failure_chain(failures),
        }) + '\n\n')
        return
