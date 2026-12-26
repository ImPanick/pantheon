# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/model_routes.py
"""Routes for model and provider management."""
import asyncio
import os
import re
import uuid
import json
import hashlib
import ipaddress
import socket
import time as _time
import logging
import httpx
# `B1022`: the probes go through `paced_http` — routed (a `NO_PROXY` range is
# honoured, `B982`) and paced (a cloud API cooling down is refused before the
# call; the operator's own servers cost nothing). Each keeps `httpx.get`'s
# `follow_redirects=False`: `_ping_endpoint` reads a redirect to tell a model
# server from this app's own login page.
from src import paced_http
from src import audit_context
from typing import List, Dict, Any, Optional
from urllib.parse import urlparse, urlunparse
from fastapi import APIRouter, HTTPException, Form, Query, Body, Request, Response
from pydantic import BaseModel
from fastapi.responses import StreamingResponse
from core.database import SessionLocal, ModelEndpoint, Session as DbSession
from core.log_safety import redact_url as _redact_url_for_log
from core.middleware import require_admin, require_operator, runs_instance
from src.constants import COOKBOOK_STATE_FILE
from src.llm_core import _detect_provider, _host_match
from src.tls_overrides import llm_verify
from src.settings import load_settings as _load_settings, save_settings as _save_settings
from src.endpoint_resolver import (
    normalize_base as _normalize_base,
    build_chat_url,
    build_models_url,
    build_headers,
    # `B2175`. The MLX DeepSeek-V4 shim rule, one copy: the endpoint resolver's,
    # which this module had re-written word for word. Mlx_lm.server may list the
    # original HF repo id though generation works only through Pantheon's local
    # shim, so the shim is kept as the model id and the raw repo id hidden.
    _filter_mlx_deepseek_v4_repo_when_shimmed,
    _is_mlx_deepseek_v4_shim_id,
)
from src.auth_helpers import effective_user, owner_filter, require_user
from src.env_flags import request_flag, request_truthy
from src.local_hosts import ANY_ADDRESS_NAMES, LOCAL_SERVER_NAMES, THIS_MACHINE_NAMES
from src.utc_clock import utcnow_naive  # `B2196`: not the deprecated datetime.utcnow()

logger = logging.getLogger(__name__)

_SPEECH_ENDPOINT_SETTINGS = (
    ("tts_provider", "tts_model", "tts-1", "Text to Speech"),
    ("stt_provider", "stt_model", "base", "Speech to Text"),
)

_ENDPOINT_SETTING_FIELDS = {
    "default_endpoint_id":  ("default_model",  "Default Model"),
    "utility_endpoint_id":  ("utility_model",   "Utility Model"),
    "research_endpoint_id": ("research_model",  "Deep Research"),
    "research_light_endpoint_id": ("research_light_model", "Deep Research light work"),   # `DR-5`
    "task_endpoint_id":     ("task_model",       "Background Tasks"),
}

_ENDPOINT_FALLBACK_FIELDS = {
    "foreground_model_fallbacks": "Foreground Model Fallbacks",
    "utility_model_fallbacks": "Utility Model Fallbacks",
    "vision_model_fallbacks":  "Vision Model Fallbacks",
}
# `default_model_fallbacks` is intentionally absent. The legacy data remains
# stored as-is even when an endpoint is removed, but no longer affects routing.


def _speech_settings_using_endpoint(settings: dict, ep_id: str) -> list:
    """Return speech settings that reference a model endpoint."""
    endpoint_ref = f"endpoint:{ep_id}"
    return [
        label
        for provider_key, _, _, label in _SPEECH_ENDPOINT_SETTINGS
        if (settings.get(provider_key) or "") == endpoint_ref
    ]


def _clear_speech_settings_for_endpoint(settings: dict, ep_id: str) -> list:
    """Reset speech settings that reference a model endpoint."""
    endpoint_ref = f"endpoint:{ep_id}"
    cleared = []
    for provider_key, model_key, default_model, label in _SPEECH_ENDPOINT_SETTINGS:
        if (settings.get(provider_key) or "") == endpoint_ref:
            settings[provider_key] = "disabled"
            settings[model_key] = default_model
            cleared.append(label)
    return cleared


def _endpoint_settings_using_endpoint(settings: dict, ep_id: str, *, include_speech: bool = False) -> list:
    """Return labels for settings and fallback chains that reference an endpoint."""
    affected = []
    for ep_key, (_, label) in _ENDPOINT_SETTING_FIELDS.items():
        if (settings.get(ep_key) or "") == ep_id:
            affected.append(label)
    for fallback_key, label in _ENDPOINT_FALLBACK_FIELDS.items():
        chain = settings.get(fallback_key) or []
        if any(isinstance(entry, dict) and (entry.get("endpoint_id") or "") == ep_id for entry in chain):
            affected.append(label)
    if include_speech:
        affected.extend(_speech_settings_using_endpoint(settings, ep_id))
    return affected


def _clear_endpoint_settings_for_endpoint(settings: dict, ep_id: str, *, include_speech: bool = False) -> list:
    """Remove an endpoint from direct settings and model fallback chains."""
    cleared = []
    for ep_key, (model_key, label) in _ENDPOINT_SETTING_FIELDS.items():
        if (settings.get(ep_key) or "") == ep_id:
            settings[ep_key] = ""
            settings[model_key] = ""
            cleared.append(label)
    for fallback_key, label in _ENDPOINT_FALLBACK_FIELDS.items():
        chain = settings.get(fallback_key)
        if not isinstance(chain, list):
            continue
        kept = [
            entry for entry in chain
            if not (isinstance(entry, dict) and (entry.get("endpoint_id") or "") == ep_id)
        ]
        if len(kept) != len(chain):
            settings[fallback_key] = kept
            cleared.append(label)
    if include_speech:
        cleared.extend(_clear_speech_settings_for_endpoint(settings, ep_id))
    return cleared


_COOKBOOK_ACTIVE_SERVE_STATUSES = {
    "starting", "loading", "ready", "running", "restarting",
}


def _active_cookbook_endpoint_ids() -> set[str]:
    """Endpoint IDs owned by active Forge serve tasks.

    Forge auto-registers endpoints with ids like ``local-*``. Those rows are
    managed lifecycle state, not durable user configuration. If a tmux stream is
    stopped or an old task lingers, the row must stop participating in model
    selection and defaults.
    """
    try:
        if not os.path.exists(COOKBOOK_STATE_FILE):
            return set()
        with open(COOKBOOK_STATE_FILE, "r", encoding="utf-8") as fh:
            raw = fh.read()
        state = json.loads(raw)
    except Exception:
        return set()
    out: set[str] = set()
    for task in state.get("tasks") or []:
        if not isinstance(task, dict) or task.get("type") != "serve":
            continue
        if str(task.get("status") or "").lower() not in _COOKBOOK_ACTIVE_SERVE_STATUSES:
            continue
        ep_id = task.get("_endpointId") or task.get("endpointId") or task.get("endpoint_id")
        if ep_id:
            out.add(str(ep_id))
    return out


def _disable_stale_cookbook_local_endpoints(db) -> int:
    """Disable enabled cookbook endpoints whose serve task is no longer active."""
    active_ids = _active_cookbook_endpoint_ids()
    if not active_ids:
        return 0
    stale = (
        db.query(ModelEndpoint)
        .filter(ModelEndpoint.is_enabled == True)  # noqa: E712
        .filter(ModelEndpoint.id.like("local-%"))
        .filter(~ModelEndpoint.id.in_(active_ids))
        .all()
    )
    if not stale:
        return 0
    settings = _load_settings()
    touched_settings = False
    for ep in stale:
        ep.is_enabled = False
        ep.model_refresh_mode = "disabled"
        if _clear_endpoint_settings_for_endpoint(settings, ep.id):
            touched_settings = True
        logger.info("Disabled stale Forge endpoint %s (%s @ %s)", ep.id, ep.name, ep.base_url)
    if touched_settings:
        _save_settings(settings)
    db.commit()
    return len(stale)


def _clear_user_pref_endpoint_refs(all_prefs: dict, ep_id: str) -> int:
    """Remove endpoint references from scoped or legacy-flat user preferences."""
    if not isinstance(all_prefs, dict):
        return 0
    users = all_prefs.get("_users")
    # A mixed store can contain auth-disabled foreground policy at the root
    # alongside named-owner preferences. Both are active namespaces; legacy
    # `default_model_fallbacks` remains untouched by the field allowlist.
    pref_sets = [all_prefs]
    if isinstance(users, dict):
        pref_sets.extend(users.values())
    cleared_users = 0
    for prefs in pref_sets:
        if isinstance(prefs, dict) and _clear_endpoint_settings_for_endpoint(prefs, ep_id):
            cleared_users += 1
    return cleared_users


def _endpoint_visible_model_ids(ep: Any) -> List[str]:
    """Known visible model ids for an endpoint, including pinned/manual ids."""
    if ep is None:
        return []
    return _visible_models(
        getattr(ep, "cached_models", None),
        getattr(ep, "hidden_models", None),
        getattr(ep, "pinned_models", None),
    )


def _default_endpoint_needs_assignment(
    current_default_id: str,
    enabled_endpoint_ids,
    *,
    current_default_endpoint: Any = None,
    current_default_model: str = "",
) -> bool:
    """Whether the global default chat endpoint should be (re)assigned.

    True when nothing is configured yet, or the configured default no longer
    resolves to an enabled endpoint (e.g. the user disabled it). Without the
    second case, adding a new endpoint after disabling the previous default
    leaves `default_endpoint_id` pointing at the disabled endpoint, so features
    that read the raw setting (Memory → Tidy) fail with "No default model
    configured" even though an enabled endpoint exists. See #3586.
    """
    if not current_default_id:
        return True
    if current_default_id not in enabled_endpoint_ids:
        return True
    if current_default_endpoint is None:
        return False
    if not (current_default_model or "").strip():
        return True
    visible = _endpoint_visible_model_ids(current_default_endpoint)
    return bool(visible and current_default_model not in visible)


# Loopback hosts a user might type for a local model server (LM Studio,
# llama.cpp, vLLM, …). Inside Docker these point at the *container*, not the
# host the server actually runs on.
_ANY_BIND_HOSTS = ANY_ADDRESS_NAMES
_LOOPBACK_HOSTS = THIS_MACHINE_NAMES


def _docker_host_gateway_reachable() -> bool:
    """True when we run inside a container whose host is reachable via
    ``host.docker.internal`` (compose maps it to ``host-gateway``). Returns
    False on native installs and on container setups without the mapping, so
    the loopback rewrite below stays a no-op there."""
    # `B2472`: the one container test, which knows Podman.
    from src.host_docker_access import running_in_container
    if not running_in_container():
        return False
    try:
        socket.getaddrinfo("host.docker.internal", None)
        return True
    except OSError:
        return False

def _container_loopback_reachable(base_url: str, timeout: float = 0.2) -> bool:
    """True when the requested loopback host:port is already reachable from
    inside the current container.

    This distinguishes "a model server running alongside Pantheon in the same
    container" from "a model server running on the Docker host". Only the
    latter should be rewritten to host.docker.internal.
    """
    try:
        parsed = urlparse(base_url)
    except Exception:
        return False
    host = (parsed.hostname or "").lower()
    port = parsed.port
    if host not in _LOOPBACK_HOSTS or not port:
        return False
    probe_host = "::1" if host == "::1" else "127.0.0.1"
    family = socket.AF_INET6 if probe_host == "::1" else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            sock.connect((probe_host, port))
        return True
    except OSError:
        return False


def _rewrite_loopback_for_docker(base_url: str, *, container_local: bool = False) -> str:
    """Rewrite a loopback model-endpoint URL to ``host.docker.internal`` when
    running in Docker. A URL like ``http://localhost:1234/v1`` (the LM Studio
    default) otherwise targets the Pantheon container itself, so the probe gets
    a connection error and the endpoint is rejected with a misleading "No
    models found for that provider/key".

    Forge local serves are the opposite case: Pantheon started the model
    server inside the same container/process environment, so the saved endpoint
    must remain container-local. In that mode, normalize a bind address such as
    0.0.0.0 to a connectable loopback host, but do not jump to the Docker host.
    """
    try:
        parsed = urlparse(base_url)
    except Exception:
        return base_url
    host = (parsed.hostname or "").lower()
    if host not in _LOOPBACK_HOSTS:
        return base_url
    if container_local:
        if host in _ANY_BIND_HOSTS:
            netloc = "127.0.0.1" + (f":{parsed.port}" if parsed.port else "")
            return urlunparse(parsed._replace(netloc=netloc))
        return base_url
    if host in _ANY_BIND_HOSTS and not _docker_host_gateway_reachable():
        netloc = "127.0.0.1" + (f":{parsed.port}" if parsed.port else "")
        return urlunparse(parsed._replace(netloc=netloc))
    if _container_loopback_reachable(base_url):
        return base_url
    if not _docker_host_gateway_reachable():
        return base_url
    netloc = "host.docker.internal" + (f":{parsed.port}" if parsed.port else "")
    return urlunparse(parsed._replace(netloc=netloc))


# ── Curated model lists per provider ──
# For cloud providers that return 100+ models, only show these by default.
# A model ID matches if it starts with or equals a curated entry.
# `D-2026-10-07-02` §1 (`B1259`). ORDER, NEVER OFFER. These lists rank the
# names a provider's own list call answered — `_curate_models` puts a listed
# `gpt-5` ahead of a listed `gpt-3.5-turbo-0613` — and that is all they may do.
# They used to be offered: appended to the Z.AI and Kimi coding plans' listings,
# and answered whole for any of these hosts whose listing failed. A name here
# that the provider did not list is never shown (`_probe_endpoint`).
_PROVIDER_CURATED = {
    "openai": [
        "gpt-6", "gpt-5.2", "gpt-5.2-pro", "gpt-5", "gpt-5-pro", "gpt-5-mini", "gpt-5-nano",
        "gpt-4o", "gpt-4o-mini", "o3", "o4-mini", "gpt-4.1", "gpt-4.1-mini", "gpt-4.1-nano",
        "gpt-image-1.5", "gpt-image-1", "dall-e-3", "tts-1", "whisper-1",
    ],
    "anthropic": [
        "claude-opus-5-6", "claude-sonnet-5-6", "claude-haiku-5-5", "claude-fable-5-2",
        "claude-opus-5", "claude-sonnet-5", "claude-haiku-5", "claude-fable-5",
        "claude-sonnet-4", "claude-opus-4", "claude-haiku-4",
        "claude-sonnet-4-5", "claude-haiku-3-5",
    ],
    "zai": [
        "glm-5", "glm-5.1", "glm-5v-turbo", "glm-4.7", "glm-4.7-flash",
        "glm-4.6", "glm-4.6v",
        "glm-4.5", "glm-4.5v", "glm-4.5-air", "glm-4.5-flash",
    ],
    "zai-coding": [
        "glm-5.1", "glm-5v-turbo", "glm-5-turbo", "glm-4.7", "glm-4.5-air",
    ],
    "kimi-code": [
        "kimi-for-coding",
    ],
    "deepseek": [
        "deepseek-v4", "deepseek-flash", "deepseek-chat", "deepseek-reasoner",
    ],
    "groq": [
        "openai/gpt-oss-120b", "openai/gpt-oss-20b",
        "groq/compound", "groq/compound-mini",
        "llama-3.1-8b-instant",
        "llama-3.3-70b-versatile",
        "llama-4-scout-17b-16e-instruct",
        "llama-4-maverick-17b-128e-instruct",
    ],
    "mistral": [
        "mistral-large-latest", "mistral-medium-latest", "mistral-small-latest",
    ],
    "together": [
        "meta-llama/Llama-4-Scout-17B-16E-Instruct",
        "meta-llama/Llama-4-Maverick-17B-128E-Instruct",
        "deepseek-ai/DeepSeek-R1",
        "Qwen/Qwen2.5-72B-Instruct-Turbo",
    ],
    "fireworks": [
        "accounts/fireworks/models/llama4-scout-instruct-basic",
        "accounts/fireworks/models/llama4-maverick-instruct-basic",
        "accounts/fireworks/models/deepseek-r1",
    ],
    "google": [
        "gemini-3.5", "gemini-3.1", "gemini-3",
        "gemini-2.5-flash", "gemini-2.5-pro", "gemini-2.0-flash",
    ],
    "xai": [
        "grok-4.3", "grok-4", "grok-4-fast", "grok-3", "grok-3-fast",
    ],
}

# Map hostnames → curated-list keys for providers whose _detect_provider()
# returns a generic value (e.g. "openai") but deserve their own curated list.
# "openrouter" is a sentinel meaning "no curation — show all models as curated".
# Entries are matched by hostname equality or subdomain suffix (via _host_match),
# so e.g. "deepseek.com" covers api.deepseek.com without matching the substring
# inside an unrelated URL.
_HOST_TO_CURATED = (
    ("z.ai", "zai"),
    ("deepseek.com", "deepseek"),
    ("groq.com", "groq"),
    ("mistral.ai", "mistral"),
    ("together.xyz", "together"),
    ("together.ai", "together"),
    ("fireworks.ai", "fireworks"),
    ("googleapis.com", "google"),
    ("x.ai", "xai"),
    ("nvidia.com", "nvidia"),
    ("openrouter.ai", "openrouter"),
    ("ollama.com", "ollama"),
)


def _match_provider_curated(base_url: str, provider: str) -> str:
    """Return the curated-list key for a given endpoint.

    Checks path-based overrides first (for hosts serving multiple plans),
    then matches the base URL's hostname against known providers, and
    finally falls back to the raw provider string from _detect_provider().
    """
    # Path-based overrides for hosts that serve multiple curated lists.
    parsed = urlparse(base_url)
    if _host_match(base_url, "z.ai") and "/api/coding" in (parsed.path or ""):
        return "zai-coding"
    if _host_match(base_url, "kimi.com") and "/coding" in (parsed.path or ""):
        return "kimi-code"
    for domain, key in _HOST_TO_CURATED:
        if _host_match(base_url, domain):
            return key
    return provider


def _curate_models(model_ids, provider):
    """Partition model_ids into (curated, extra) based on provider's curated list.
    If no curated list exists for the provider, returns (model_ids, [])."""
    if provider == "openrouter":
        return model_ids, []
    curated_list = _PROVIDER_CURATED.get(provider)
    if not curated_list:
        return model_ids, []
    curated = []
    extra = []
    def _best_match_idx(mid):
        """Return index of the longest matching curated entry, or -1."""
        best_i, best_len = -1, 0
        for i, entry in enumerate(curated_list):
            if (mid == entry or mid.startswith(entry)) and len(entry) > best_len:
                best_i, best_len = i, len(entry)
        return best_i

    for mid in model_ids:
        if _best_match_idx(mid) >= 0:
            curated.append(mid)
        else:
            extra.append(mid)
    # Sort curated models by their priority order in the curated list
    curated.sort(key=lambda mid: (_best_match_idx(mid), mid))
    return curated, extra


def _truthy(value: str | None) -> bool:
    """The HTTP request-field rule, which now lives in one place (`B97`).

    This function is where the eight words came from: it read
    `("true", "1", "yes", "on")` at three body fields while thirteen other HTTP
    sites read `== "true"`, and neither was reachable from the other's callers.
    Kept as a name rather than deleted — its call sites read better saying
    `_truthy(container_local)` — but it is no longer a *rule*, it is a spelling
    of one.
    """
    return request_flag(value)


_ENDPOINT_KINDS = {"auto", "local", "api", "proxy"}
_REFRESH_MODES = {"auto", "manual", "disabled"}


def _normalize_endpoint_kind(value: Any) -> str:
    kind = str(value or "auto").strip().lower()
    return kind if kind in _ENDPOINT_KINDS else "auto"


def _normalize_refresh_mode(value: Any, endpoint_kind: str = "auto") -> str:
    mode = str(value or "").strip().lower()
    kind = _normalize_endpoint_kind(endpoint_kind)
    if mode in ("manual", "disabled"):
        return mode
    if mode == "auto" and kind != "proxy":
        return "auto"
    # Proxies default to manual cached-first behavior. Normal local/API
    # endpoints keep automatic bounded refreshes.
    return "manual" if kind == "proxy" else "auto"


def _endpoint_kind(ep: Any) -> str:
    return _normalize_endpoint_kind(getattr(ep, "endpoint_kind", None))


def _endpoint_refresh_mode(ep: Any, endpoint_kind: str | None = None) -> str:
    return _normalize_endpoint_refresh_mode(
        getattr(ep, "model_refresh_mode", None),
        endpoint_kind or _endpoint_kind(ep),
        getattr(ep, "base_url", ""),
    )


def _endpoint_refresh_interval(ep: Any, category: str) -> float:
    raw = getattr(ep, "model_refresh_interval", None)
    try:
        val = int(raw) if raw is not None else 0
    except Exception:
        val = 0
    if val > 0:
        return float(max(30, val))
    return 60.0 if category == "local" else 3600.0


def _endpoint_refresh_timeout(ep: Any, category: str) -> float:
    raw = getattr(ep, "model_refresh_timeout", None)
    try:
        val = int(raw) if raw is not None else 0
    except Exception:
        val = 0
    if val > 0:
        return float(max(1, min(60, val)))
    # llama.cpp and other local OpenAI-compatible servers can block briefly
    # while warming/loading. A 2s local timeout makes working endpoints flicker
    # offline before /v1/models is ready.
    # `D-2026-10-07-02` §1: an API listing that times out now takes the
    # endpoint's names away (nothing unlisted is offered), so the background
    # ask gets 10 s, not 2 — it runs in its own thread and a catalog the size
    # of OpenRouter's can take longer than 2 s to answer.
    return 10.0


def _manual_refresh_timeout(ep: Any, category: str, requested: Any = None) -> float:
    """Timeout for explicit user-triggered model-list refreshes.

    Background refreshes stay short. A manual refresh is the one path where a
    large proxy may legitimately need 15-30s to aggregate its catalog.
    """
    requested_val = _parse_positive_int(requested, minimum=1, maximum=60)
    if requested_val is not None:
        return float(requested_val)
    stored = _parse_positive_int(getattr(ep, "model_refresh_timeout", None), minimum=1, maximum=60)
    if category == "local":
        return float(stored) if stored is not None else _endpoint_refresh_timeout(ep, category)
    return float(max(stored or 30, 30))


def _parse_model_list(raw: Any) -> List[str]:
    """Return a sanitized list of model ids from JSON/list/comma text."""
    if raw is None:
        return []
    value = raw
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
            if isinstance(parsed, list):
                value = parsed
            else:
                value = re.split(r"[\n,]+", text)
        except Exception:
            value = re.split(r"[\n,]+", text)
    if not isinstance(value, list):
        return []
    out = []
    seen = set()
    for item in value:
        mid = str(item or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append(mid)
    return out


def _parse_positive_int(raw: Any, *, minimum: int = 1, maximum: int = 86400) -> Optional[int]:
    try:
        val = int(str(raw).strip())
    except Exception:
        return None
    if val < minimum:
        return None
    return min(val, maximum)


def _explicit_model_list_timeout(base_url: str, endpoint_kind: str = "auto", requested: Any = None) -> float:
    """Timeout for explicit user-triggered model-list fetches during setup."""
    requested_val = _parse_positive_int(requested, minimum=1, maximum=60)
    if requested_val is not None:
        return float(requested_val)
    kind = _normalize_endpoint_kind(endpoint_kind)
    category = _classify_endpoint(base_url, kind)
    if kind in ("api", "proxy") or category == "api":
        return 30.0
    return 15.0 if category == "local" else (3.0 if _is_ollama_base(base_url) else 2.0)


def _effective_model_settings(ep: Any, chat_url: str, listed) -> Dict[str, Dict[str, Any]]:
    """`B2478`. ``{model: settings}`` for this endpoint's listed models that an
    admin gave settings (`B2476`, `B2477`), each as `model_settings.settings_for`
    resolves it for a call to *chat_url*, so a model two endpoints on one
    address both set shows nothing, as nothing applies. Never raises."""
    try:
        from src import model_settings as _ms
        stored = _ms.parse_stored(getattr(ep, "model_settings", None))
        out = {}
        for model in stored:
            if model in listed:
                effective = _ms.settings_for(chat_url, model)
                if effective:
                    out[model] = effective
        return out
    except Exception:   # noqa: BLE001 — a listing never fails over this
        return {}


def _cached_model_ids(ep: Any) -> List[str]:
    return _parse_model_list(getattr(ep, "cached_models", None))


def _hidden_model_ids(ep: Any) -> set:
    return set(_parse_model_list(getattr(ep, "hidden_models", None)))


def _is_ollama_base(base_url: str) -> bool:
    try:
        parsed = urlparse(base_url)
        host = (parsed.hostname or "").lower()
        return parsed.port == 11434 or "ollama" in host
    except Exception:
        return "ollama" in (base_url or "").lower()


# Prefixes/substrings for models that are NOT chat-completions-capable
_NON_CHAT_PREFIXES = (
    "dall-e", "tts-", "whisper", "text-embedding", "embedding",
    "davinci", "babbage", "moderation", "omni-moderation",
    "sora", "gpt-image", "chatgpt-image",
    # embedding / retrieval / non-chat models (common across providers)
    "snowflake/arctic-embed", "nvidia/nv-embed", "embed",
)
_NON_CHAT_CONTAINS = (
    "-realtime", "-transcribe", "-tts", "-codex",
    "codex-", "content-safety", "-safety", "-reward", "nvclip",
    "kosmos", "fuyu", "deplot", "vila", "neva",
    "gliner", "riva", "-parse", "-embedqa", "-nemoretriever",
    "topic-control", "calibration",
    "ai-synthetic-video", "cosmos-reason2",
    "bge", "llama-guard",
    # `B1789`: embedding and reranker names as Ollama lists them
    # (nomic-embed-text, mxbai-embed-large, qwen3-embedding, jina-reranker-v2).
    "-embed", "rerank",
)
_NON_CHAT_EXACT_PREFIXES = (
    "gpt-audio",  # gpt-audio, gpt-audio-mini etc. (not gpt-4o-audio-preview which is chat)
    "gpt-3.5-turbo-instruct",  # legacy OpenAI completions model
)


def _is_chat_model(model_id: str) -> bool:
    """Return True if the model ID looks like a chat/completions-capable model."""
    if not isinstance(model_id, str):
        # Non-compliant upstreams can return non-string IDs (e.g. int/None);
        # treat them as chat-capable rather than crashing on .lower().
        return True
    mid = model_id.lower()
    for prefix in _NON_CHAT_PREFIXES:
        if mid.startswith(prefix):
            return False
    for prefix in _NON_CHAT_EXACT_PREFIXES:
        if mid.startswith(prefix):
            return False
    for substr in _NON_CHAT_CONTAINS:
        if substr in mid:
            return False
    return True


def _delete_orphaned_provider_auth(db, auth_id: Optional[str], exclude_ep_id: Optional[str] = None) -> bool:
    """Delete a ProviderAuthSession once no endpoint still references it."""
    if not auth_id:
        return False
    from core.database import ProviderAuthSession
    still_referenced = db.query(ModelEndpoint.id).filter(
        ModelEndpoint.provider_auth_id == auth_id,
        ModelEndpoint.id != exclude_ep_id,
    ).first()
    if still_referenced is not None:
        return False
    auth_row = db.query(ProviderAuthSession).filter(ProviderAuthSession.id == auth_id).first()
    if auth_row is None:
        return False
    db.delete(auth_row)
    return True


def _safe_detect_provider(base_url: str) -> str:
    """Best-effort provider detection that must not break endpoint probing."""
    try:
        return _detect_provider(base_url)
    except Exception as exc:
        logger.debug("Provider detection failed for %s: %s", base_url, exc)
        return ""


def _safe_build_models_url(base_url: str) -> str:
    """Build a /models URL without letting optional provider imports break probes."""
    try:
        return build_models_url(base_url)
    except ValueError:
        raise
    except Exception as exc:
        logger.debug("Model URL detection failed for %s: %s", base_url, exc)
        return f"{(base_url or '').rstrip('/')}/models"


def _safe_build_headers(api_key: Optional[str], base_url: str) -> dict:
    """Build auth headers without letting optional provider imports break probes."""
    try:
        return build_headers(api_key, base_url)
    except Exception as exc:
        logger.debug("Header detection failed for %s: %s", base_url, exc)
        return {"Authorization": f"Bearer {api_key}"} if api_key else {}


def _is_discovery_only_provider(provider: str) -> bool:
    return provider == "chatgpt-subscription"


def _resolve_probe_key(ep) -> Optional[str]:
    """API key/bearer to probe an endpoint with."""
    try:
        from src.endpoint_resolver import resolve_endpoint_runtime
        _base, key = resolve_endpoint_runtime(ep, owner=getattr(ep, "owner", None))
        return key
    except Exception as exc:
        logger.warning("Probe key resolution failed for %s: %s", getattr(ep, "id", "?"), exc)
        return None


def _probe_single_model(base: str, api_key: str, model_id: str, timeout: int = 10, with_tools: bool = False) -> dict:
    """Send a realistic completion request to a single model. Returns {status, latency_ms, error?}."""
    provider = _safe_detect_provider(base)
    if _is_discovery_only_provider(provider):
        return {"status": "ok", "latency_ms": 0, "skipped": True}
    messages = [
        {"role": "system", "content": "You are a helpful assistant."},
        {"role": "user", "content": "Say OK"},
    ]
    # Simple tool definition to test tool support
    _test_tools = [{"type": "function", "function": {"name": "test", "description": "Test tool", "parameters": {"type": "object", "properties": {}}}}] if with_tools else None

    if provider == "anthropic":
        from src.llm_core import _normalize_anthropic_url, _build_anthropic_headers, _build_anthropic_payload
        target_url = _normalize_anthropic_url(base)
        auth_headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        h = _build_anthropic_headers(auth_headers)
        payload = _build_anthropic_payload(model_id, messages, 0.0, 5)
        if _test_tools:
            payload["tools"] = [{"name": "test", "description": "Test tool", "input_schema": {"type": "object", "properties": {}}}]
    elif provider == "ollama":
        from src.llm_core import _build_ollama_payload
        target_url = build_chat_url(base)
        h = _safe_build_headers(api_key, base)
        h["Content-Type"] = "application/json"
        payload = _build_ollama_payload(model_id, messages, 0.0, 5, stream=False, tools=_test_tools)
    else:
        target_url = build_chat_url(base)
        h = _safe_build_headers(api_key, base)
        h["Content-Type"] = "application/json"
        from src.llm_core import _omit_temperature, _uses_max_completion_tokens
        _max_key = "max_completion_tokens" if _uses_max_completion_tokens(model_id) else "max_tokens"
        payload = {"model": model_id, "messages": messages, _max_key: 5}
        # Reasoning models (o1/o3/o4/gpt-5) reject an explicit temperature, so a
        # probe that hardcodes one falsely reports a working endpoint as failing.
        # `B2941`: asked of the rule the chat itself uses, Kimi's included.
        if not _omit_temperature(provider, model_id):
            payload["temperature"] = 0.0
        if _test_tools:
            payload["tools"] = _test_tools

    # `B2941`. What the chat would do, or the test calls a model that answers
    # broken: room for a model that reasons first (OpenAI answers 400 when five
    # tokens end inside the reasoning), and a field the server names as not
    # taken left out and asked again.
    from src import model_request_rules as _rules
    for _field in ("max_tokens", "max_completion_tokens"):
        if _field in payload:
            payload[_field] = _rules.with_reasoning_room(target_url, model_id, provider, payload[_field])
    _rules.apply_learned(payload, target_url, model_id)

    try:
        while True:
            t0 = _time.time()
            r = paced_http.post_sync(target_url, headers=h, json=payload, timeout=timeout, verify=llm_verify(),
                                     follow_redirects=False)   # `B1022`
            latency = round((_time.time() - t0) * 1000)
            if r.is_success or not _rules.learn_from_refusal(target_url, model_id, r.status_code,
                                                             r.text, payload):
                break
            _rules.apply_learned(payload, target_url, model_id)
        if r.is_success:
            return {"status": "ok", "latency_ms": latency}
        else:
            # Extract error detail from response body
            error_msg = f"HTTP {r.status_code}"
            try:
                body = r.json()
                if "error" in body:
                    err = body["error"]
                    if isinstance(err, dict):
                        error_msg = err.get("message", error_msg)[:120]
                    elif isinstance(err, str):
                        error_msg = err[:120]
            except Exception:
                pass
            return {"status": "fail", "latency_ms": latency, "error": error_msg}
    except httpx.TimeoutException:
        return {"status": "timeout", "latency_ms": timeout * 1000, "error": f"Timed out ({timeout}s)"}
    except Exception as e:
        return {"status": "fail", "error": str(e)[:80]}


# Hostnames / IP prefixes that indicate a local endpoint
_LOCAL_HOSTS = LOCAL_SERVER_NAMES
_PRIVATE_NETWORKS = (
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
)
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _local_ip_literal(host: str) -> bool:
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return any(ip in network for network in _PRIVATE_NETWORKS) or ip in _TAILSCALE_CGNAT


def _route_locality(url: str) -> str:
    """`B2420`. ``"local"`` or ``"cloud"``: the answer the route guard and the
    provider badge use (`src/route_locality.locality`), shown beside each
    endpoint so the admin sees what a labeled chat will."""
    from src.route_locality import locality
    return locality(url)


def _classify_endpoint(base_url: str, endpoint_kind: str = "auto") -> str:
    """Return 'local' if the endpoint URL points to a private/local address, else 'api'.
    Includes the Tailscale CGNAT range (100.64.0.0/10) so tailnet-hosted
    servers (e.g. Forge serve endpoints) get reachability-probed too."""
    kind = _normalize_endpoint_kind(endpoint_kind)
    if kind == "local":
        return "local"
    if kind in ("api", "proxy"):
        return "api"
    try:
        host = urlparse(base_url).hostname or ""
        if host in _LOCAL_HOSTS or _local_ip_literal(host):
            return "local"
    except Exception:
        pass
    return "api"


def _effective_endpoint_kind(ep: Any, base_url: str) -> str:
    """Return explicit kind, with a legacy proxy heuristic for keyed /v1 URLs."""
    kind = _endpoint_kind(ep)
    if kind != "auto":
        return kind
    if getattr(ep, "api_key", None) and not _is_ollama_base(base_url):
        try:
            path = (urlparse(base_url).path or "").rstrip("/")
            if path.endswith("/v1") or "/openai" in path:
                return "proxy"
        except Exception:
            pass
    return "auto"


def _is_loading_model_response(resp: Any) -> bool:
    if getattr(resp, "status_code", None) != 503:
        return False
    try:
        body = resp.text or ""
    except Exception:
        body = ""
    return "loading model" in body.lower()



def _openai_model_ids(data: Any) -> List[str]:
    """Extract OpenAI-style model IDs.

    Accepts both standard ``{"data": [{"id": ...}]}`` responses and bare
    ``[{"id": ...}]`` lists returned by some OpenAI-compatible providers.
    Tolerates non-dict/non-list bodies and non-string IDs, returning only
    non-empty string IDs.
    """
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        items = data.get("data")
    else:
        items = None
    return [m["id"] for m in (items or [])
            if isinstance(m, dict) and isinstance(m.get("id"), str) and m["id"]]


def _ollama_model_names(data: Any) -> List[str]:
    """Extract native-Ollama model names (``{"models": [{"name"|"model": ...}]}``).

    Same tolerance as :func:`_openai_model_ids`: a non-dict body or non-string
    value is skipped rather than crashing, preserving name-then-model precedence.
    """
    items = data.get("models") if isinstance(data, dict) else None
    out: List[str] = []
    for m in (items or []):
        if not isinstance(m, dict):
            continue
        v = m.get("name") or m.get("model")
        if isinstance(v, str) and v:
            out.append(v)
    return out


def _is_google_api_base(base_url: str) -> bool:
    try:
        return (urlparse(base_url).hostname or "").lower() == "generativelanguage.googleapis.com"
    except Exception:
        return False


def _normalize_endpoint_refresh_mode(value: Any, endpoint_kind: str = "auto", base_url: str = "") -> str:
    if not str(value or "").strip() and _is_google_api_base(base_url):
        return "manual"
    return _normalize_refresh_mode(value, endpoint_kind)


def _google_native_root(base_url: str) -> str:
    """Return the Gemini native API root for a Google endpoint.

    Chat calls may be configured against Google's OpenAI-compatible
    `/openai` path, but model catalog reads should use the native Models API
    so we get Google's current Model resource shape.
    """
    try:
        parsed = urlparse(base_url)
    except Exception:
        return "https://generativelanguage.googleapis.com/v1beta"
    path = (parsed.path or "").rstrip("/")
    if path.endswith("/openai"):
        path = path[: -len("/openai")].rstrip("/")
    if not path:
        path = "/v1beta"
    return urlunparse(parsed._replace(path=path, query="", fragment="")).rstrip("/")


def _google_native_models_url(base_url: str) -> str:
    return _google_native_root(base_url) + "/models"


def _google_model_id_from_item(item: Any) -> str:
    if not isinstance(item, dict):
        return ""
    value = item.get("baseModelId") or item.get("name") or item.get("model") or ""
    return str(value or "").strip().removeprefix("models/")


def _google_model_supports_chat(item: Any) -> bool:
    """Return whether a native Google Model resource supports chat generation."""
    if not isinstance(item, dict):
        return False
    methods = item.get("supportedGenerationMethods")
    if not isinstance(methods, list):
        return False
    chat_methods = {"generateContent", "generateMessage", "generateText", "generateAnswer"}
    return any(method in chat_methods for method in methods)


def _probe_google_models(base_url: str, api_key: str = None, timeout: int = 5, page_size: int = 1000) -> List[str]:
    """Read Google's native paginated Models API.

    This intentionally returns only provider-reported model IDs. Capability
    mapping is handled by the model capability reader and must not infer from
    names here.
    """
    url = _google_native_models_url(base_url)
    try:
        page_size = min(max(int(page_size or 1000), 1), 1000)
    except Exception:
        page_size = 1000
    headers = {"Accept": "application/json"}
    if api_key:
        headers["x-goog-api-key"] = api_key
    params: Dict[str, Any] = {"pageSize": page_size}
    models: List[str] = []
    seen = set()
    page_token = ""
    for _ in range(20):
        request_params = dict(params)
        if page_token:
            request_params["pageToken"] = page_token
        r = paced_http.get_sync(url, headers=headers, params=request_params, timeout=timeout,
                                verify=llm_verify(), follow_redirects=False)   # `B1022`
        r.raise_for_status()
        data = r.json()
        for item in data.get("models") or []:
            if not _google_model_supports_chat(item):
                continue
            model_id = _google_model_id_from_item(item)
            if model_id and model_id not in seen:
                seen.add(model_id)
                models.append(model_id)
        page_token = str(data.get("nextPageToken") or "").strip()
        if not page_token:
            break
    return models


def _probe_endpoint(base_url: str, api_key: str = None, timeout: int = 5,
                    outcome: Optional[Dict[str, Any]] = None) -> List[str]:
    """Ask an endpoint which models it serves; the names it answered, or `[]`.

    `D-2026-10-07-02` §1 (`B1259`). Only an answer counts. Three stand-ins used
    to fill this list when the endpoint did not give one, and each put a model
    in the picker that nothing had listed: an unkeyed Anthropic endpoint whose
    `/v1/models` failed answered a built-in list of ten `claude-*` names
    (`ANTHROPIC_MODELS`); the Z.AI and Kimi coding plans had `_PROVIDER_CURATED`
    names appended to what they did list; and any host `_PROVIDER_CURATED`
    knows (Groq, Mistral, xAI, …) answered its curated list when the listing
    failed outright — a dead key showed eight Groq models. All three are gone:
    what the provider's own list call named, or nothing.

    `outcome`, when given, says how the ask went, for the line a person reads
    when nothing came back: `{"answered": True}` when the endpoint answered
    (an empty list is an answer — Ollama with nothing pulled), else
    `{"error": "<short reason>"}`, with `"loading": True` for a server that
    says it is still loading its model.
    """
    from src.endpoint_resolver import resolve_url
    from src.llm_core import httpx_get_kimi_aware
    out = outcome if isinstance(outcome, dict) else {}

    def _failed(reason: str, *, loading: bool = False) -> List[str]:
        out["error"] = (str(reason or "") or "no answer")[:160]
        if loading:
            out["loading"] = True
        return []

    def _answered(models: List[str]) -> List[str]:
        out["answered"] = True
        out.pop("error", None)
        return models

    base = resolve_url(_normalize_base(base_url))
    provider = _safe_detect_provider(base)
    if provider == "chatgpt-subscription":
        from src.chatgpt_subscription import fetch_available_models
        if api_key:
            models = fetch_available_models(api_key, timeout=timeout)
            return _answered(models) if models else _failed("the account listed no models")
        return _failed("not signed in")
    if _is_google_api_base(base):
        try:
            return _answered(_probe_google_models(base, api_key, timeout=timeout))
        except httpx.HTTPStatusError as e:
            status = e.response.status_code if e.response is not None else "unknown"
            logger.warning(f"Google native models probe failed: HTTP {status}")
            return _failed(f"HTTP {status}")
        except Exception as e:
            logger.warning(f"Google native models probe failed: {e}")
            return _failed(str(e))
    if provider == "anthropic":
        # Anthropic's own list call, `GET /v1/models` with the key in
        # `x-api-key`. No answer, no names.
        url = _safe_build_models_url(base)
        headers = {"anthropic-version": "2023-06-01"}
        if api_key:
            headers["x-api-key"] = api_key
        try:
            r = paced_http.get_sync(url, headers=headers, timeout=timeout, verify=llm_verify(),
                                    follow_redirects=False)   # `B1022`
            r.raise_for_status()
            return _answered(_openai_model_ids(r.json()))
        except httpx.HTTPStatusError as e:
            status = e.response.status_code if e.response is not None else "unknown"
            logger.warning(f"Anthropic /v1/models failed: HTTP {status}")
            return _failed(f"HTTP {status}")
        except Exception as e:
            logger.warning(f"Anthropic /v1/models failed: {e}")
            return _failed(str(e))
    url = _safe_build_models_url(base)
    headers = _safe_build_headers(api_key, base)
    try:
        r = httpx_get_kimi_aware(url, headers, timeout=timeout, verify=llm_verify())
        r.raise_for_status()
        data = r.json()
        # OpenAI format: {"data": [{"id": "model-name"}]}
        models = _openai_model_ids(data)
        # Ollama format: {"models": [{"name": "model-name"}]}
        if not models:
            models = _ollama_model_names(data)
        if models:
            return _answered([m for m in models if _is_chat_model(m)])
        if isinstance(data, (dict, list)):
            out["answered"] = True
    except httpx.HTTPStatusError as e:
        if e.response is not None and _is_loading_model_response(e.response):
            logger.info("Endpoint still loading model at %s", _redact_url_for_log(url))
            return _failed("loading model", loading=True)
        status = e.response.status_code if e.response is not None else "unknown"
        if api_key:
            logger.warning("Failed to probe %s with API key: HTTP %s", _redact_url_for_log(url), status)
            return _failed(f"HTTP {status}")
        logger.warning("Failed to probe %s: %s", _redact_url_for_log(url), e)
        out["error"] = f"HTTP {status}"
    except Exception as e:
        if api_key:
            logger.warning("Failed to probe %s with API key: %s", _redact_url_for_log(url), e)
            return _failed(str(e))
        logger.warning("Failed to probe %s: %s", _redact_url_for_log(url), e)
        out["error"] = str(e)[:160] or "no answer"

    # Older Ollama builds and some proxies expose native /api/tags even when
    # the OpenAI-compatible /v1/models path is unavailable.
    try:
        parsed = urlparse(base)
        if parsed.port == 11434 or "ollama" in (parsed.hostname or "").lower():
            root = base[:-3].rstrip("/") if base.endswith("/v1") else base
            r = paced_http.get_sync(root + "/api/tags", timeout=timeout, verify=llm_verify(),
                                    follow_redirects=False)   # `B1022`
            r.raise_for_status()
            data = r.json()
            models = _ollama_model_names(data)
            if models:
                return _answered([m for m in models if _is_chat_model(m)])
            out["answered"] = True
            out.pop("error", None)
    except Exception as e:
        logger.debug(f"Ollama /api/tags probe failed for {base}: {e}")
    if not out.get("answered") and not out.get("error"):
        out["error"] = "no answer"
    return []


def _ping_endpoint(base_url: str, api_key: str = None, timeout: float = 1.5) -> Dict[str, Any]:
    """Reachability probe that does not require installed/listed models."""
    from src.endpoint_resolver import resolve_url
    base = resolve_url(_normalize_base(base_url))
    headers = _safe_build_headers(api_key, base)

    # Ollama exposes /v1/models (OpenAI-compatible) AND native /api/version,
    # /api/tags. Probe native paths for Ollama-style endpoints, but avoid using
    # /models as a generic health check because large proxy catalogs can be slow.
    parsed_base = urlparse(base)
    looks_like_ollama = (
        parsed_base.port == 11434
        or "ollama" in (parsed_base.hostname or "").lower()
    )

    def _is_loading_model_response(r) -> bool:
        if getattr(r, "status_code", None) != 503:
            return False
        try:
            body = r.text or ""
        except Exception:
            body = ""
        return "loading model" in body.lower()

    def _result_from_response(r) -> Dict[str, Any]:
        if 300 <= r.status_code < 400:
            loc = r.headers.get("location", "")
            if loc.startswith("/login") or "/login" in loc:
                return {
                    "reachable": False,
                    "status_code": r.status_code,
                    "error": "That is Pantheon, not a model server. Use the Ollama URL, usually http://host.docker.internal:11434/v1 in Docker.",
                }
            return {"reachable": False, "status_code": r.status_code, "error": f"HTTP {r.status_code} redirect"}
        if 200 <= r.status_code < 300:
            return {
                "reachable": True,
                "status_code": r.status_code,
                "error": None,
            }
        if _is_loading_model_response(r):
            return {
                "reachable": True,
                "loading": True,
                "status_code": r.status_code,
                "error": "Loading model",
            }
        return {"reachable": False, "status_code": r.status_code, "error": f"HTTP {r.status_code}"}

    last_error: Optional[str] = None

    try:
        if looks_like_ollama:
            root = base
            for suffix in ("/v1", "/api"):
                if root.endswith(suffix):
                    root = root[: -len(suffix)].rstrip("/")
                    break
            for path in ("/api/version", "/api/tags"):
                try:
                    r = paced_http.get_sync(root + path, headers=headers, timeout=timeout,
                                            verify=llm_verify(), follow_redirects=False)   # `B1022`
                    result = _result_from_response(r)
                    if result["reachable"]:
                        return result
                    last_error = result.get("error")
                except Exception as e:
                    last_error = str(e)[:120]
    except Exception:
        pass

    try:
        r = paced_http.get_sync(base, headers=headers, timeout=timeout, verify=llm_verify(),
                                follow_redirects=False)   # `B1022`: a redirect is read, not followed
        result = _result_from_response(r)
        if result["reachable"]:
            return result
        sc = result.get("status_code") or 0
        if 400 <= sc < 500 and sc not in (401, 403):
            models_url = _safe_build_models_url(base)
            try:
                r2 = paced_http.get_sync(models_url, headers=headers, timeout=timeout,
                                         verify=llm_verify(), follow_redirects=False)   # `B1022`
                result2 = _result_from_response(r2)
                if result2["reachable"]:
                    return result2
            except Exception:
                pass
        if sc:
            return result
        last_error = result.get("error") or last_error
    except Exception as e:
        last_error = str(e)[:120]

    return {"reachable": False, "status_code": None, "error": last_error}



def _model_endpoint_error_message(base_url: str, ping: Dict[str, Any] = None) -> str:
    """Return a provider-aware error message for failed endpoint probes.

    Surfaces the URL we actually probed and, when the endpoint looks like
    LM Studio (port 1234 or hostname match), adds a hint about loading a
    model and confirming the Developer Server is running. The user previously
    saw a generic "No models found for that provider/key" with no way to
    tell whether the URL was wrong, the server was down, or the server was
    reachable but had no model loaded (issue #25).
    """
    ping = ping or {}
    error = ping.get("error")
    from src.endpoint_resolver import build_models_url
    try:
        probed = build_models_url(base_url) or base_url
    except Exception:
        probed = base_url
    parsed = urlparse(base_url)
    host = (parsed.hostname or "").lower()
    is_ollama = parsed.port == 11434 or "ollama" in host or "ollama" in base_url.lower()
    is_lmstudio = (
        parsed.port == 1234
        or "lmstudio" in host
        or "lm-studio" in host
        or "lm_studio" in host
    )

    if is_lmstudio:
        parts = [
            "LM Studio is reachable, but no models were reported.",
            f"Probed {probed}.",
        ]
        if error:
            parts.append(f"Last probe error: {error}.")
        parts.append(
            "Open LM Studio, load at least one model, and confirm the "
            "Developer Server is running on port 1234."
        )
        parts.append(
            "Base URL should be http://localhost:1234/v1 (native) or "
            "http://host.docker.internal:1234/v1 (Docker)."
        )
        return " ".join(parts)

    if is_ollama:
        parts = ["No Ollama models found for that endpoint."]
        parts.append(f"Probed {probed}.")
        if error:
            parts.append(f"Last probe error: {error}.")
        parts.append("Check that Ollama is running and that the base URL is correct.")
        parts.append("For native/local installs, use http://localhost:11434/v1.")
        parts.append("For Docker, use http://host.docker.internal:11434/v1 when Ollama runs on the host.")
        parts.append("Run `ollama list` to confirm at least one model is installed.")
        return " ".join(parts)

    if error:
        return f"No models found for that provider/key. Probed {probed}. Last probe error: {error}."

    return f"No models found for that provider/key. Probed {probed}."


def _normalize_model_ids(value):
    """Coerce a model-ID input into a clean, ordered list of strings.

    Accepts a list, a JSON-encoded list string, or a comma/newline separated
    string (handy for form or backend API input). Trims whitespace, drops
    empty and non-string values, and de-duplicates preserving first-seen order.
    """
    if value is None:
        return []
    items = value
    if isinstance(value, str):
        text = value.strip()
        if not text:
            return []
        try:
            parsed = json.loads(text)
        except Exception:
            parsed = None
        items = parsed if isinstance(parsed, list) else re.split(r"[,\n]", text)
    if not isinstance(items, list):
        return []
    out, seen = [], set()
    for item in items:
        if not isinstance(item, str):
            continue
        s = item.strip()
        if not s or s in seen:
            continue
        seen.add(s)
        out.append(s)
    return out


def _merge_model_ids(*lists):
    """Concatenate model-ID lists, de-duplicating and preserving order."""
    out, seen = [], set()
    for ids in lists:
        for m in (ids or []):
            if not isinstance(m, str) or m in seen:
                continue
            seen.add(m)
            out.append(m)
    return out


def _model_display_name(model_id: str) -> str:
    if _is_mlx_deepseek_v4_shim_id(model_id):
        return str(model_id or "").rstrip("/").split("/")[-1] or "DeepSeek-V4-Flash-4bit"
    return str(model_id or "").split("/")[-1]


def _visible_models(cached_models, hidden_models, pinned_models=None):
    """Merge cached + pinned model IDs, then filter out hidden ones.

    Pinned IDs are admin-entered and may not appear in cached_models (e.g.
    cloud deployment IDs the provider does not list in /v1/models). Returns an
    ordered, de-duplicated list of visible IDs.
    """
    # Normalize each input so JSON strings, lists, comma/newline strings, and
    # malformed strings are all handled without raising.
    merged = _merge_model_ids(
        _normalize_model_ids(cached_models),
        _normalize_model_ids(pinned_models),
    )
    merged = _filter_mlx_deepseek_v4_repo_when_shimmed(merged)
    if not hidden_models:
        return merged
    hidden = set(_normalize_model_ids(hidden_models))
    return [m for m in merged if m not in hidden]


def _picker_requires_pinning(base_url: str, kind: str) -> bool:
    return _classify_endpoint(base_url, kind) == "api"


def _has_explicit_pinned_models(ep) -> bool:
    """Whether pinned_models was deliberately written for this endpoint.

    API endpoints use pinned_models as an allow-list. An explicit empty JSON
    list means "show no models"; it must not fall back to the old hidden-list
    migration behavior.
    """
    raw = getattr(ep, "pinned_models", None)
    return raw is not None and str(raw).strip() != ""


def _legacy_visible_api_models(ep) -> List[str]:
    """Return API models selected under the old hidden-list picker.

    Before API endpoints switched to an explicit allow-list, selected models
    were represented as cached_models minus hidden_models. Existing OpenRouter
    rows can therefore have many checked models and an empty pinned_models
    field. Treat that old state as the initial pinned list so settings and chat
    agree after upgrade.
    """
    return _visible_models(
        _cached_model_ids(ep),
        getattr(ep, "hidden_models", None),
        None,
    )


def _picker_models_for_endpoint(ep, base_url: str, kind: str):
    """Return `(offered, pinned)`: the names this endpoint offers, and the
    admin's pinned list as stored.

    API providers expose remote inventory from /v1/models. Default to that
    visible inventory until an explicit pinned-model allow-list is saved.
    Local/self-hosted endpoints keep the older hide-list behavior.

    `D-2026-10-07-02` §1 (`B1259`): **offered means listed.** `cached_models`
    holds what the endpoint's latest listing answered and is emptied when a
    listing fails (`_store_listing`), so it is the one record of what is
    enumerated (`Law 7`). A pinned name is the admin's choice, kept as stored;
    it is offered when the endpoint lists it and not before. It used to be
    offered either way ("cloud deployment IDs the provider does not list") —
    a typed name that nothing listed, in the picker. The one exception is a
    pinned path on disk: the Forge's MLX shim for DeepSeek-V4, which
    `mlx_lm.server` serves under that path while listing the repo id.
    """
    pinned = _normalize_model_ids(getattr(ep, "pinned_models", None))
    listed = _cached_model_ids(ep)
    if _picker_requires_pinning(base_url, kind):
        if not _has_explicit_pinned_models(ep):
            pinned = _legacy_visible_api_models(ep)
        listed_set = set(listed)
        return [m for m in pinned if m in listed_set], pinned
    on_disk = [m for m in pinned if _is_mlx_deepseek_v4_shim_id(m)]
    return _visible_models(
        listed,
        getattr(ep, "hidden_models", None),
        on_disk,
    ), pinned


# ── What each endpoint's latest listing said (`D-2026-10-07-02` §1) ──────────
#
# The owner, 2026-10-07: *"never populate a fabricated model … Pantheon will
# only ever show models successfully enumerated."* `cached_models` is that
# record: written by a listing that answered, emptied by one that did not, so
# an endpoint that stopped answering says so instead of offering what it once
# listed. It was kept on failure ("never clears a non-empty cached model list
# on timeout/failure"), which is how a dead server's three models stayed in
# the picker, dimmed, clickable, failing in 0.2 s (`CHAT-M-23`).
#
# The reason for the line lives here, in memory: after a restart an endpoint
# with nothing listed says it is not answering until it is asked again.
_LISTING_STATE: Dict[str, Dict[str, Any]] = {}
# A listing that just failed is not asked again for this long unless a person
# presses Retry — a chat or a task naming a dead endpoint must not wait on it
# once per message.
_LISTING_RETRY_AFTER = 30.0
_LISTING_LISTENERS: List[Any] = []


def _invalidate_models_cache() -> None:
    """Tell `/api/models`' per-user cache that a listing changed.

    Module-level so `routes/copilot_routes.py` and
    `routes/chatgpt_subscription_routes.py` can call it — they have imported
    this name since they were written, and it existed only inside
    `setup_model_routes`, so the import failed inside their `try` and the new
    endpoint waited out the 30 s cache.
    """
    for listener in list(_LISTING_LISTENERS):
        try:
            listener()
        except Exception as exc:  # a stale listener must not stop the others
            logger.debug("model list cache listener failed: %s", exc)


def _store_listing(ep: Any, models: Optional[List[str]], outcome: Optional[Dict[str, Any]] = None) -> bool:
    """Write what a listing answered onto `ep` (the caller commits).

    Names → `cached_models`; no names → `None`, so nothing is offered until
    the endpoint answers again. Returns whether the row changed.
    """
    outcome = outcome or {}
    ep_id = str(getattr(ep, "id", "") or "")
    now = _time.time()
    ids = [m for m in (models or []) if isinstance(m, str) and m]
    if ids:
        _LISTING_STATE[ep_id] = {"ok": True, "at": now}
        new_value = json.dumps(ids)
    else:
        _LISTING_STATE[ep_id] = {
            "ok": False,
            "at": now,
            "answered": bool(outcome.get("answered")),
            "loading": bool(outcome.get("loading")),
            "error": str(outcome.get("error") or ""),
        }
        new_value = None
    changed = getattr(ep, "cached_models", None) != new_value
    ep.cached_models = new_value
    return changed


def _listing_failed_recently(ep: Any) -> bool:
    state = _LISTING_STATE.get(str(getattr(ep, "id", "") or "")) or {}
    return state.get("ok") is False and (_time.time() - float(state.get("at") or 0)) < _LISTING_RETRY_AFTER


def endpoint_down_line(ep: Any) -> str:
    """The one line said for an endpoint that offers nothing right now."""
    name = (getattr(ep, "name", "") or "").strip() or "This endpoint"
    state = _LISTING_STATE.get(str(getattr(ep, "id", "") or "")) or {}
    if state.get("loading"):
        return f"{name} is loading its model."
    if state.get("answered"):
        # A local server that is up with nothing loaded answers an empty list
        # (Strata does this until a model is loaded), so say that plainly.
        if (getattr(ep, "endpoint_kind", "") or "").lower() == "local":
            return f"{name} answered, but has no model loaded."
        return f"{name} lists no models."
    # A list call answered 401/403 did answer: it refused the credential.
    # Driven (fx4-models, 8751): an Anthropic key Anthropic refuses read
    # "isn't answering", which says the wrong why.
    error = str(state.get("error") or "")
    if error.startswith(("HTTP 401", "HTTP 403")):
        if getattr(ep, "api_key", None) or getattr(ep, "provider_auth_id", None):
            return f"{name} refused its key."
        return f"{name} wants a key."
    # Two local servers on one machine (LM Studio and Strata, Cybertooth,
    # 2026-12-07): one stopped listing while the other ran, Retry included,
    # and the line said "isn't answering" whatever the server did. A 404 from
    # something else on that port, a 503 from a server that could not start
    # its engine and a list that took too long all read alike. The line says
    # which, so the cause is on the screen and not in a log.
    status = re.match(r"HTTP (\d{3})\b", error)
    if status:
        return f"{name} answered HTTP {status.group(1)} when asked for its models."
    low = error.lower()
    if "rate-limited us" in low:
        return f"{name} asked Pantheon to slow down, so it is waiting before asking again."
    if any(k in low for k in ("refused", "all connection attempts failed")):
        return f"Nothing is listening at {name}'s address."
    if "timed out" in low or "timeout" in low:
        return f"{name} didn't answer in time."
    return f"{name} isn't answering."


PICK_ANOTHER = "Pick another from the model menu."


def unusable_model_sentence(ep: Any, model: str, then: str = PICK_ANOTHER,
                            listed: Optional[List[str]] = None) -> str:
    """Why `model` on `ep` cannot be used now — what happened, then what to do
    (Doc 2 § 5, rule 7). `ep` None: the endpoint it named is gone. `listed`:
    what it offers, when the caller has just asked it."""
    short = str(model or "").rstrip("/").split("/")[-1]
    if ep is None:
        return f"{short or 'That model'}'s endpoint is gone. {then}"
    if not (offered_models(ep) if listed is None else listed):
        return f"{endpoint_down_line(ep)} {then}"
    name = (getattr(ep, "name", "") or "").strip() or "its endpoint"
    return f"{short or 'That model'} isn't listed by {name} now. {then}"


def offered_models(ep: Any) -> List[str]:
    """The names `ep` offers right now — the picker's list for it, and the
    one every other door asks (`Law 7`): listed, and not turned off."""
    base = _normalize_base(getattr(ep, "base_url", "") or "")
    kind = _effective_endpoint_kind(ep, base)
    return _picker_models_for_endpoint(ep, base, kind)[0]


def _listing_key(ep: Any) -> Optional[str]:
    """The credential a listing is asked with: the row's key, or for a
    signed-in provider (ChatGPT) the current access token."""
    if getattr(ep, "provider_auth_id", None):
        return _resolve_probe_key(ep)
    return getattr(ep, "api_key", None)


def relist_endpoint(ep_id: str, *, force: bool = False, timeout: Optional[float] = None) -> List[str]:
    """Ask one endpoint for its models now, store the answer, return what it
    offers. A listing that failed under `_LISTING_RETRY_AFTER` ago is not asked
    again unless `force` — Retry forces; a chat send or a task run does not."""
    db = SessionLocal()
    try:
        ep = db.query(ModelEndpoint).filter(
            ModelEndpoint.id == ep_id, ModelEndpoint.is_enabled == True  # noqa: E712
        ).first()
        if ep is None:
            return []
        if not force and _listing_failed_recently(ep):
            return offered_models(ep)
        base = _normalize_base(getattr(ep, "base_url", "") or "")
        kind = _effective_endpoint_kind(ep, base)
        category = _classify_endpoint(base, kind)
        outcome: Dict[str, Any] = {}
        try:
            ids = _probe_endpoint(base, _listing_key(ep),
                                  timeout=timeout or _manual_refresh_timeout(ep, category),
                                  outcome=outcome)
        except Exception as exc:
            logger.warning("Listing %s failed: %s", ep_id, exc)
            ids, outcome = [], {"error": str(exc)[:160]}
        if _store_listing(ep, ids, outcome):
            db.commit()
            _invalidate_models_cache()
        return offered_models(ep)
    finally:
        db.close()


def _api_key_fingerprint(api_key: Optional[str]) -> str:
    """Stable, non-secret label for distinguishing same-URL credentials."""
    key = (api_key or "").strip()
    if not key:
        return ""
    return hashlib.sha256(key.encode("utf-8")).hexdigest()[:8]


def _tool_transport_view(row, models) -> Dict[str, Any]:
    """What the agent will actually do about tools on this endpoint.

    `P3-22`. `supports_tools` decides whether an endpoint is sent tool schemas
    at all, it is a tri-state (`None` = "work it out"), and until this row there
    was **no way for an admin to set it and no way to see what it resolved to**.
    Showing a stored value would not have answered the question either: `None`
    is the default, so the honest answer is what the ladder produces, and the
    only way for that to stay true is to call the same function the agent calls
    (`resolve_tool_transport`) rather than describe it a second time — `H19` is
    this project's record of what a second copy of a decision table costs.

    `model` matters only while nothing is declared, so `model_dependent` says
    whether the sample below had any say. An endpoint that declares an answer
    gives the same one for every model it serves.
    """
    from src.agent_loop import resolve_tool_transport, tool_schema_offer

    declared = getattr(row, "supports_tools", None)
    sample = (models or [""])[0] or ""
    try:
        is_api, _native, _compat = resolve_tool_transport(
            declared, getattr(row, "base_url", "") or "", sample
        )
        offer = tool_schema_offer(declared, getattr(row, "base_url", "") or "", sample)
    except Exception as exc:
        # Never take the endpoint list down for a badge (`P3-17`: and never
        # quietly, either — an admin looking at a blank field deserves a log).
        logger.warning("Could not resolve tool transport for endpoint %s: %s",
                       getattr(row, "id", "?"), exc)
        return {"declared": declared, "resolved": None, "offer": None,
                "sample_model": sample, "model_dependent": declared is None}
    return {
        "declared": declared,
        "resolved": "native" if is_api else "fenced",
        # `B1301`. `resolved` answers "which prompt and which parser", and that
        # is no longer the same question as "does the request carry a `tools`
        # array": an endpoint nobody has declared now gets **both** channels.
        # Shown as its own field rather than folded into `resolved`, because an
        # admin reading "fenced" and a request carrying 23 schemas is exactly
        # the kind of disagreement `P3-22` exists to end (`Law 10`).
        "offer": offer,
        "sample_model": sample,
        # `offer` does not depend on the model at all; `resolved` still does
        # while nothing is declared. Kept as it was so the hint beside the
        # select keeps meaning what it meant.
        "model_dependent": declared is None,
    }


def _parse_supports_tools(value: Any) -> Optional[bool]:
    """The tri-state `supports_tools` field, from a form string or JSON.

    `P3-22`. There were **two** parsers for this one field and they disagreed:
    `POST /api/models/endpoints` read a form string and accepted
    `true/1/yes` and `false/0/no`, while `PATCH /model-endpoints/{id}` read a
    JSON body through a dict lookup that knew `true/false/'true'/'false'/1/0`
    and nothing else — so `"yes"` created an endpoint with native tools and
    then silently reset it to Auto the next time anybody saved the row.

    Anything unrecognised is `None`, which is the tri-state's "work it out"
    and the right answer for a value nobody meant: the alternative is
    guessing `False` and quietly taking tools away from an endpoint that had
    them.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        return True if value == 1 else (False if value == 0 else None)
    # `B97`. These eight words are the HTTP boundary's rule and this function
    # is where they were first written down; `env_flags.request_truthy` is now
    # where they live, and its three-valued answer is exactly the one `P3-22`
    # needed here — unrecognised stays `None`, i.e. *work it out*.
    return request_truthy(value)


def setup_model_routes(model_discovery):
    router = APIRouter(prefix="/api")

    # ---- Model list cache ----
    import time as _time
    # Per-user cache: { owner_key: {"data": ..., "time": ...} }. owner_key is
    # the username (or "" for the unconfigured / single-user case). Without
    # this every user shared the same cached result and the picker showed
    # whichever admin's endpoint list happened to populate it first.
    _models_cache: dict = {}
    _MODELS_CACHE_TTL = 30  # seconds

    def _invalidate_models_cache() -> None:
        """Clear the per-user /api/models cache. Call after any change that
        affects the visible endpoint list (CRUD on ModelEndpoint, prefs
        flip)."""
        _models_cache.clear()

    # The module-level `_invalidate_models_cache` (a listing stored outside
    # this router — `relist_endpoint`, the Copilot and ChatGPT links) reaches
    # this router's cache. One router per process; a rebuilt one replaces it.
    _LISTING_LISTENERS[:] = [_invalidate_models_cache]

    # Track model-list refreshes by URL+key. This prevents repeated picker/API
    # opens from starting duplicate /models probes, and gives slow/offline
    # providers a cooldown after failures.
    _refresh_state: Dict[str, Dict[str, Any]] = {}
    _refresh_inflight = {"v": False}  # coarse single-flight guard
    _REFRESH_FAILURE_BASE = 300.0
    _REFRESH_FAILURE_MAX = 3600.0

    def _refresh_key(base: str, api_key: Optional[str]) -> str:
        return f"{base.rstrip('/')}\x00{api_key or ''}"

    def _ts(value: Any) -> float:
        try:
            return float(value.timestamp()) if value else 0.0
        except Exception:
            return 0.0

    def _failure_delay(fails: int, *, empty_local: bool = False) -> float:
        if fails <= 0:
            return 0.0
        if empty_local:
            return min(5.0 * (2 ** max(0, fails - 1)), 30.0)
        return min(_REFRESH_FAILURE_BASE * (2 ** max(0, fails - 1)), _REFRESH_FAILURE_MAX)

    def _should_refresh_endpoint(ep: Any, now: float, force: bool = False) -> tuple[bool, Dict[str, Any]]:
        base = _normalize_base(getattr(ep, "base_url", "") or "")
        kind = _effective_endpoint_kind(ep, base)
        category = _classify_endpoint(base, kind)
        mode = _endpoint_refresh_mode(ep, kind)
        cached = _cached_model_ids(ep)
        key = _refresh_key(base, getattr(ep, "api_key", None))
        state = _refresh_state.get(key, {})

        info = {
            "id": getattr(ep, "id", ""),
            "base": base,
            # `D-2026-10-07-02` §1: a signed-in provider is listed with its
            # current token, not the empty `api_key` — a failed listing now
            # takes the endpoint's names away, so it must be a real ask.
            "api_key": _listing_key(ep) if getattr(ep, "provider_auth_id", None) else getattr(ep, "api_key", None),
            "kind": kind,
            "category": category,
            "mode": mode,
            "key": key,
            "timeout": _endpoint_refresh_timeout(ep, category),
        }
        if not base:
            return False, info
        if state.get("inflight"):
            return False, info
        if mode in ("manual", "disabled") and not force:
            return False, info
        fails = int(state.get("fail_count") or 0)
        if fails and not force:
            last_failure = float(state.get("last_failure") or 0.0)
            empty_local = (
                not cached
                and category == "local"
                # `img-` too: a Forge image server registers before it can
                # answer, and nothing is offered until it does.
                and str(getattr(ep, "id", "") or "").startswith(("local-", "img-"))
            )
            if now - last_failure < _failure_delay(fails, empty_local=empty_local):
                return False, info
        if cached and not force:
            interval = _endpoint_refresh_interval(ep, category)
            last_good = float(state.get("last_success") or 0.0) or _ts(getattr(ep, "updated_at", None)) or _ts(getattr(ep, "created_at", None))
            if last_good and now - last_good < interval:
                return False, info
        return True, info

    def _refresh_caches_bg(force: bool = False):
        """Background thread: safely refresh model caches with per-base single-flight.

        The public /api/models path stays cached-first. This refresh never clears
        a non-empty cached model list on timeout/failure, and proxy/manual
        endpoints are skipped unless explicitly forced."""
        import threading
        if _refresh_inflight["v"]:
            return  # already running
        _refresh_inflight["v"] = True

        def _do():
            try:
                from concurrent.futures import ThreadPoolExecutor, as_completed
                db = SessionLocal()
                changed = False
                try:
                    if _disable_stale_cookbook_local_endpoints(db):
                        changed = True
                    endpoints = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True).all()
                    now = _time.time()
                    groups: Dict[str, Dict[str, Any]] = {}
                    for ep in endpoints:
                        ok, info = _should_refresh_endpoint(ep, now, force=force)
                        if not ok:
                            continue
                        groups.setdefault(info["key"], {
                            "base": info["base"],
                            "api_key": info["api_key"],
                            "timeout": info["timeout"],
                            "endpoint_ids": [],
                        })["endpoint_ids"].append(info["id"])

                    for key in groups:
                        st = _refresh_state.setdefault(key, {})
                        st["inflight"] = True
                        st["last_attempt"] = now

                    def _probe_one(key: str, data: Dict[str, Any]):
                        outcome: Dict[str, Any] = {}
                        try:
                            ids = _probe_endpoint(data["base"], data.get("api_key"), timeout=data.get("timeout") or 2,
                                                  outcome=outcome)
                            return key, data["endpoint_ids"], ids, outcome
                        except Exception as e:
                            return key, data["endpoint_ids"], None, {"error": str(e)[:160]}

                    if groups:
                        with ThreadPoolExecutor(max_workers=min(4, len(groups))) as pool:
                            futures = [pool.submit(_probe_one, key, data) for key, data in groups.items()]
                            for fut in as_completed(futures):
                                key, endpoint_ids, ids, outcome = fut.result()
                                st = _refresh_state.setdefault(key, {})
                                # `D-2026-10-07-02` §1: what the listing
                                # answered, or nothing — a failure no longer
                                # keeps the names it listed before.
                                for ep_id in endpoint_ids:
                                    ep_obj = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
                                    if ep_obj and _store_listing(ep_obj, ids, outcome):
                                        changed = True
                                if ids:
                                    st["last_success"] = _time.time()
                                    st["fail_count"] = 0
                                    st.pop("last_failure", None)
                                else:
                                    st["last_failure"] = _time.time()
                                    st["fail_count"] = int(st.get("fail_count") or 0) + 1
                                st["inflight"] = False
                        db.commit()
                finally:
                    db.close()
                if changed:
                    _invalidate_models_cache()
            except Exception as e:
                logger.warning('Background endpoint refresh failed: %s', e)
            finally:
                for st in _refresh_state.values():
                    st["inflight"] = False
                _refresh_inflight["v"] = False
        threading.Thread(target=_do, daemon=True).start()

    def _fetch_models(owner: str = "", is_admin: bool = False):
        """Return model list from cached data (instant). Background refresh keeps caches fresh.

        SECURITY: filters endpoints by `owner` — without this the picker
        leaked every admin-added endpoint (and the model list behind each
        one) to every authenticated user. NULL-owner rows are treated as
        legacy/shared so existing configs still appear after migration.

        Admins see EVERY endpoint (they manage the global pool, and the
        scoped filter was making the picker disappear for them).
        """
        items = []

        db = SessionLocal()
        try:
            if _disable_stale_cookbook_local_endpoints(db):
                _invalidate_models_cache()
            q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
            if owner and not is_admin:
                # Regular users see: their own endpoints + null-owner
                # (legacy / shared). Admins see everything.
                q = owner_filter(q, ModelEndpoint, owner)
            endpoints = q.all()
        finally:
            db.close()

        for ep in endpoints:
            base = _normalize_base(ep.base_url)
            provider = _safe_detect_provider(base)
            ep_model_type = getattr(ep, "model_type", None) or "llm"
            # Build correct URL based on provider
            chat_url = build_chat_url(base)
            kind = _effective_endpoint_kind(ep, base)
            category = _classify_endpoint(base, kind)
            model_ids, pinned = _picker_models_for_endpoint(ep, base, kind)

            if model_ids:
                curated_key = _match_provider_curated(base, None)
                curated, extra = _curate_models(model_ids, curated_key)
                # Pinned models are admin-selected — they always belong in the
                # primary curated list, not buried in extras. Only a pinned
                # name the endpoint listed (`D-2026-10-07-02` §1): this loop
                # used to append every pinned name, listed or not.
                listed = set(model_ids)
                for m in pinned:
                    if m in listed and m not in curated:
                        curated.append(m)
                extra = [m for m in extra if m not in pinned]
                items.append({
                    "host": "custom",
                    "port": 0,
                    "url": chat_url,
                    "models": curated,
                    "models_display": [_model_display_name(mid) for mid in curated],
                    "models_extra": extra,
                    "models_extra_display": [_model_display_name(mid) for mid in extra],
                    "endpoint_id": ep.id,
                    "endpoint_name": ep.name,
                    "category": category,
                    "endpoint_kind": kind,
                    "model_type": ep_model_type,
                    # `B2478`: what an admin set for each listed model, as the
                    # calls will use it (none when two endpoints disagree).
                    "model_settings": _effective_model_settings(ep, chat_url, listed),
                })
            else:
                # `D-2026-10-07-02` §1. Nothing listed: the endpoint is shown
                # as one line saying so (`down_line`), with Retry, and no
                # names — not the ones it listed before.
                items.append({
                    "host": "custom",
                    "port": 0,
                    "url": chat_url,
                    "models": [],
                    "models_display": [],
                    "models_extra": [],
                    "models_extra_display": [],
                    "endpoint_id": ep.id,
                    "endpoint_name": ep.name,
                    "category": category,
                    "endpoint_kind": kind,
                    "model_type": ep_model_type,
                    "offline": True,
                    "down_line": endpoint_down_line(ep),
                })

        return {"hosts": [], "items": items}

    @router.get("/models")
    def api_models(request: Request, refresh: bool = False, background: bool = False,
                   retry: str = ""):
        """Get available models — per-user (caller sees only their endpoints +
        legacy/shared null-owner rows). Cached per-user for 30s.

        `retry=<endpoint id>` is the picker's Retry on an endpoint that is not
        answering (`D-2026-10-07-02` §1): that endpoint is asked for its
        models now, the answer stored, and the fresh list returned — for any
        person who can see the endpoint, not only an admin."""
        # Require auth; "" is the unconfigured single-user mode, treated as
        # "see everything" by _fetch_models.
        try:
            if getattr(request.state, "api_token", False):
                scopes = set(getattr(request.state, "api_token_scopes", []) or [])
                if "chat" not in scopes:
                    raise HTTPException(403, "API token is not scoped for chat")
                if not getattr(request.state, "api_token_owner", None):
                    raise HTTPException(403, "API token has no owner")
            owner = effective_user(request) or ""

            # Reject anonymous in configured deployments — no leaking the model
            # list to unauthenticated callers.
            auth_mgr = getattr(request.app.state, "auth_manager", None)
            if not owner and auth_mgr is not None and getattr(auth_mgr, "is_configured", False):
                raise HTTPException(401, "Not authenticated")
        except HTTPException:
            raise
        except Exception as e:
            logger.error("Auth gate error in GET /api/models, failing closed: %s", e)
            raise HTTPException(status_code=500, detail="Internal error")
        # Admins see every endpoint (they manage the global pool); regular
        # users get the owner-scoped view.
        _is_admin = False
        try:
            auth_mgr = getattr(request.app.state, "auth_manager", None)
            if owner and auth_mgr is not None and getattr(auth_mgr, "is_admin", None):
                _is_admin = bool(auth_mgr.is_admin(owner))
        except Exception:
            _is_admin = False
        retry_id = (retry or "").strip()
        if retry_id:
            db = SessionLocal()
            try:
                q = db.query(ModelEndpoint).filter(
                    ModelEndpoint.id == retry_id, ModelEndpoint.is_enabled == True  # noqa: E712
                )
                if owner and not _is_admin:
                    q = owner_filter(q, ModelEndpoint, owner)
                target = q.first()
                if target is None:
                    raise HTTPException(404, "That model endpoint is gone.")
                category = _classify_endpoint(_normalize_base(target.base_url or ""),
                                              _effective_endpoint_kind(target, _normalize_base(target.base_url or "")))
                retry_timeout = min(_manual_refresh_timeout(target, category), 15.0)
            finally:
                db.close()
            relist_endpoint(retry_id, force=True, timeout=retry_timeout)
            _models_cache.clear()
            refresh = False
        now = _time.time()
        # Cache key includes the admin flag so a demotion / promotion doesn't
        # serve the wrong scoped view from cache.
        _cache_key = (owner, _is_admin)
        cache_entry = _models_cache.get(_cache_key)
        if not refresh and cache_entry is not None and (now - cache_entry["time"]) < _MODELS_CACHE_TTL:
            return cache_entry["data"]
        result = _fetch_models(owner=owner, is_admin=_is_admin)
        _models_cache[_cache_key] = {"data": result, "time": now}
        # Kick off background refresh to update caches from live endpoints.
        # Page boot can opt out with background=false so opening Pantheon does
        # not start endpoint probes against slow/offline model servers.
        if background or refresh:
            _refresh_caches_bg(force=refresh)
        return result

    # Brief cache for local-probe results so picker-open doesn't hammer
    # endpoint health checks every time. 8s TTL — long enough to amortize cost,
    # short enough that a freshly-killed local server shows as offline
    # within ~8s of the user noticing.
    _LOCAL_PROBE_TTL = 8.0
    _local_probe_cache: Dict[str, Any] = {"data": None, "time": 0.0}
    _local_probe_inflight: Dict[str, Any] = {"task": None}

    @router.get("/model-endpoints/probe-local")
    async def probe_local_endpoints(request: Request):
        """Fast parallel reachability check for LOCAL endpoints only.
        Cloud endpoints (api.openai.com, api.anthropic.com, etc.) are
        assumed up. Local endpoints get a 1.5s cheap reachability probe so the UI
        can dim stale entries pointing at dead vLLM servers. Returns
        {ep_id: {alive, latency_ms, error}}."""
        require_operator(request)
        now = _time.time()
        if (_local_probe_cache["data"] is not None and
                (now - _local_probe_cache["time"]) < _LOCAL_PROBE_TTL):
            return _local_probe_cache["data"]

        import asyncio as _asyncio
        task = _local_probe_inflight.get("task")
        if task is not None and not task.done():
            return await task

        async def _compute_local_probe() -> Dict[str, Any]:
            db = SessionLocal()
            try:
                if _disable_stale_cookbook_local_endpoints(db):
                    _invalidate_models_cache()
                endpoints = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True).all()
                local_eps = []
                for ep in endpoints:
                    base = _normalize_base(ep.base_url)
                    kind = _effective_endpoint_kind(ep, base)
                    if _classify_endpoint(base, kind) == "local":
                        local_eps.append((ep.id, base, ep.api_key))
            finally:
                db.close()

            grouped: Dict[str, Dict[str, Any]] = {}
            for ep_id, base, api_key in local_eps:
                key = _refresh_key(base, api_key)
                grouped.setdefault(key, {"base": base, "api_key": api_key, "endpoint_ids": []})["endpoint_ids"].append(ep_id)

            async def _probe_one(data: Dict[str, Any]) -> Dict[str, Any]:
                t0 = _time.time()
                try:
                    # Bumped 1.5s → 3.5s. The previous 1.5s budget was clipping
                    # local vLLM endpoints on Tailscale links where the model
                    # server is still loading (Qwen3.5-122B takes 2–3 min to
                    # warm); /v1/models can take 500–2500 ms on a busy box,
                    # which pushed _ping_endpoint's full path-discovery sweep
                    # past the cap and marked the row offline despite the
                    # user actively chatting with it.
                    ping = await _asyncio.to_thread(_ping_endpoint, data["base"], data.get("api_key"), 3.5)
                    lat = round((_time.time() - t0) * 1000)
                    return {
                        "alive": bool(ping.get("reachable")),
                        "latency_ms": lat,
                        "status_code": ping.get("status_code"),
                        "error": ping.get("error"),
                    }
                except Exception as e:
                    return {"alive": False, "latency_ms": None, "status_code": None, "error": str(e)[:120]}

            results_list = await _asyncio.gather(
                *[_probe_one(data) for data in grouped.values()],
                return_exceptions=False,
            )
            results: Dict[str, Any] = {}
            for data, r in zip(grouped.values(), results_list):
                for eid in data["endpoint_ids"]:
                    results[eid] = r

            _local_probe_cache["data"] = results
            _local_probe_cache["time"] = _time.time()
            return results

        task = _asyncio.create_task(_compute_local_probe())
        _local_probe_inflight["task"] = task
        try:
            return await task
        finally:
            if _local_probe_inflight.get("task") is task:
                _local_probe_inflight["task"] = None

    @router.get("/ping")
    def ping_endpoints(request: Request):
        """Probe all enabled endpoints and return status + latency."""
        require_operator(request)
        db = SessionLocal()
        try:
            endpoints = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True).all()
        finally:
            db.close()

        results = []
        for ep in endpoints:
            base = _normalize_base(ep.base_url)
            provider = _safe_detect_provider(base)
            kind = _effective_endpoint_kind(ep, base)
            cached_count = len(_cached_model_ids(ep))
            entry = {
                "id": ep.id,
                "name": ep.name,
                "base_url": base,
                "provider": provider,
                "category": _classify_endpoint(base, kind),
                "endpoint_kind": kind,
            }
            try:
                t0 = _time.time()
                ping = _ping_endpoint(base, ep.api_key, timeout=1.5)
                entry["latency_ms"] = round((_time.time() - t0) * 1000)
                entry["status"] = "loading" if ping.get("loading") else ("online" if ping.get("reachable") or cached_count else "offline")
                entry["error"] = ping.get("error")
                # What it listed — never a count of a built-in list (`B1259`).
                entry["model_count"] = cached_count
            except Exception as e:
                entry["latency_ms"] = None
                entry["status"] = "online" if cached_count else "offline"
                entry["error"] = str(e)
                entry["model_count"] = cached_count
            results.append(entry)

        return {"endpoints": results}

    @router.post("/probe-selected")
    def probe_selected(request: Request, request_body: dict = Body(...)):
        """Probe specific models for compare pre-check. Body: {models: [{endpoint_id, model}]}."""
        require_operator(request)
        models_to_probe = request_body.get("models", [])
        if not models_to_probe:
            return {"results": []}

        db = SessionLocal()
        try:
            endpoints_cache = {}
            results = []
            for item in models_to_probe:
                ep_id = item.get("endpoint_id", "")
                model_id = item.get("model", "")
                if not model_id:
                    results.append({"model": model_id, "status": "fail", "error": "No model specified"})
                    continue

                # Cache endpoint lookups
                if ep_id and ep_id not in endpoints_cache:
                    ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
                    if ep:
                        endpoints_cache[ep_id] = {"base_url": ep.base_url, "api_key": ep.api_key}
                ep_data = endpoints_cache.get(ep_id)
                if not ep_data:
                    # Try to find by base_url from the model's endpoint field
                    endpoint_url = item.get("endpoint", "")
                    if endpoint_url:
                        ep_data = {"base_url": endpoint_url, "api_key": item.get("api_key", "")}
                    else:
                        results.append({"model": model_id, "status": "fail", "error": "Endpoint not found"})
                        continue

                base = _normalize_base(ep_data["base_url"])
                _with_tools = item.get("with_tools", False)
                result = _probe_single_model(base, ep_data.get("api_key"), model_id, timeout=8, with_tools=_with_tools)
                result["model"] = model_id
                result["endpoint_id"] = ep_id
                results.append(result)

            return {"results": results}
        finally:
            db.close()

    @router.get("/probe")
    def probe_models(request: Request, endpoint_id: Optional[str] = Query(None)):
        """Probe individual models with a tiny completion request. Streams SSE results."""
        require_operator(request)
        db = SessionLocal()
        try:
            q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
            if endpoint_id:
                q = q.filter(ModelEndpoint.id == endpoint_id)
            endpoints = q.all()
            # Detach from session
            ep_data = []
            for ep in endpoints:
                ep_data.append({
                    "id": ep.id,
                    "name": ep.name,
                    "base_url": ep.base_url,
                    "api_key": ep.api_key,
                })
        finally:
            db.close()

        if not ep_data:
            def _empty():
                yield f"data: {json.dumps({'type': 'probe_done', 'total': 0, 'ok': 0})}\n\n"
            return StreamingResponse(_empty(), media_type="text/event-stream")

        def _stream():
            total = 0
            ok_count = 0
            for ep in ep_data:
                base = _normalize_base(ep["base_url"])
                _outcome: Dict[str, Any] = {}
                all_models = _probe_endpoint(base, ep.get("api_key"), outcome=_outcome)
                # What it listed, or nothing (`D-2026-10-07-02` §1).
                db2 = SessionLocal()
                try:
                    ep_obj = db2.query(ModelEndpoint).filter(ModelEndpoint.id == ep["id"]).first()
                    if ep_obj and _store_listing(ep_obj, all_models, _outcome):
                        db2.commit()
                        _invalidate_models_cache()
                finally:
                    db2.close()
                if not all_models:
                    yield f"data: {json.dumps({'type': 'probe_start', 'endpoint': ep['name'], 'model_count': 0, 'error': 'No models found or endpoint offline'})}\n\n"
                    continue

                models = [m for m in all_models if _is_chat_model(m)]
                skipped = len(all_models) - len(models)
                yield f"data: {json.dumps({'type': 'probe_start', 'endpoint': ep['name'], 'model_count': len(models), 'skipped': skipped})}\n\n"

                for model_id in models:
                    total += 1
                    result = _probe_single_model(base, ep.get("api_key"), model_id, timeout=8)
                    result["type"] = "probe_result"
                    result["endpoint"] = ep["name"]
                    result["model"] = model_id
                    if result["status"] == "ok":
                        ok_count += 1
                    yield f"data: {json.dumps(result)}\n\n"

            yield f"data: {json.dumps({'type': 'probe_done', 'total': total, 'ok': ok_count})}\n\n"

        return StreamingResponse(_stream(), media_type="text/event-stream")

    # (`B1482`: `GET /api/providers` — a cached copy of `/api/discover`'s probe
    # that the page no longer fetched — was here.)

    @router.get("/discover")
    def discover_local(request: Request):
        """Scan local network for model servers on common ports."""
        require_operator(request)
        return model_discovery.discover_models()

    # ---- Admin: model endpoints CRUD ----

    def _person_endpoint_scope(request: Request):
        """`B683`. Who is asking for the endpoint list, and how much they see.

        `(None, None)` for whoever runs the instance (`runs_instance`): every
        endpoint, every field, as before. Anyone else signed in gets
        `(owner, allowed)` — their own and the shared endpoints (the rule
        `/api/models` applies, `owner_filter`) and of each only the models
        their privileges allow (`allowed_models`, `None` meaning unrestricted;
        `_allowed_models_for_request`, the rule a chat send is held to). A
        bearer token is refused, as it was (`require_user`)."""
        if runs_instance(request):
            return None, None
        owner = require_user(request)
        from routes.chat_helpers import _allowed_models_for_request
        return owner, _allowed_models_for_request(request)

    def _person_endpoint_view(r, visible: List[str], status: str) -> Dict[str, Any]:
        """`B683`. One endpoint as a person who does not run the instance sees
        it: what they need to pick a model on it — the fields the Assistant,
        Research and the image editor read — and nothing about its key, its
        hidden models or its listing errors, which are the operator's."""
        base = _normalize_base(r.base_url)
        kind = _effective_endpoint_kind(r, base)
        return {
            "id": r.id,
            "name": r.name,
            "base_url": r.base_url,
            "is_enabled": r.is_enabled,
            "models": visible,
            "model_count": len(visible),
            "online": status != "offline",
            "status": status,
            "model_type": getattr(r, "model_type", None) or "llm",
            "supports_tools": getattr(r, "supports_tools", None),
            "endpoint_kind": kind,
            "category": _classify_endpoint(base, kind),
        }

    @router.get("/model-endpoints")
    def list_model_endpoints(request: Request) -> List[Dict[str, Any]]:
        # `B683`. The `power-user` tier of `.pantheon/P11-AUTH-MAP.md`: this
        # was `require_admin`, so a person given `allowed_models` could not
        # see which endpoints those models are on, and the Assistant's,
        # Research's and the image editor's model menus — which read this —
        # came up empty for everyone but an admin. Whoever runs the instance
        # sees it all, as before; anyone else signed in sees the endpoints
        # they may use, each with only the models they may use.
        owner, allowed = _person_endpoint_scope(request)
        if owner is not None:
            db = SessionLocal()
            try:
                # Enabled only: a switched-off endpoint is the operator's to
                # turn back on, and nothing on it can be picked meanwhile.
                q = owner_filter(db.query(ModelEndpoint).filter(
                    ModelEndpoint.is_enabled == True), ModelEndpoint, owner)  # noqa: E712
                rows = q.order_by(ModelEndpoint.created_at).all()
                people: List[Dict[str, Any]] = []
                for r in rows:
                    visible = [m for m in offered_models(r) if allowed is None or m in allowed]
                    if allowed is not None and not visible:
                        continue  # nothing on it this person may use
                    status = "online" if _cached_model_ids(r) else "down"
                    people.append(_person_endpoint_view(r, visible, status))
                return people
            finally:
                db.close()
        db = SessionLocal()
        try:
            if _disable_stale_cookbook_local_endpoints(db):
                _invalidate_models_cache()
            rows = db.query(ModelEndpoint).order_by(ModelEndpoint.created_at).all()
            results = []
            upgraded_legacy_pins = False
            for r in rows:
                all_models = _cached_model_ids(r)
                hidden = _hidden_model_ids(r)
                pinned = _normalize_model_ids(getattr(r, "pinned_models", None))
                # Keep the list route cache-only. It feeds Settings →
                # Added Models and must render immediately; explicit
                # Refresh/Probe endpoints do the network work.
                ping = None
                base = _normalize_base(r.base_url)
                kind = _effective_endpoint_kind(r, base)
                visible, pinned = _picker_models_for_endpoint(r, base, kind)
                if _picker_requires_pinning(base, kind) and pinned and not _has_explicit_pinned_models(r):
                    r.pinned_models = json.dumps(pinned)
                    upgraded_legacy_pins = True
                model_inventory_count = len(_merge_model_ids(all_models, pinned))
                picker_requires_pinning = _picker_requires_pinning(base, kind)
                # `D-2026-10-07-02` §1: "online" means it listed something; a
                # pinned name alone used to make a dead endpoint "online". An
                # enabled endpoint that lists nothing is "empty" (it answered
                # with no models) or "down" (it did not answer) — both stay
                # out of *Clear offline*, which removes disabled rows only, as
                # before.
                _state = _LISTING_STATE.get(str(r.id)) or {}
                if all_models:
                    status = "online"
                elif not r.is_enabled:
                    status = "offline"
                elif _state.get("answered"):
                    status = "empty"
                else:
                    status = "down"
                results.append({
                    "id": r.id,
                    "name": r.name,
                    "base_url": r.base_url,
                    "has_key": bool(r.api_key),
                    "api_key_fingerprint": _api_key_fingerprint(r.api_key),
                    "is_enabled": r.is_enabled,
                    "models": visible,
                    "model_count": model_inventory_count,
                    "picker_requires_pinning": picker_requires_pinning,
                    "pinned_models": pinned,
                    "hidden_count": len(hidden),
                    "online": status != "offline",
                    "status": status,
                    "down_line": "" if all_models else endpoint_down_line(r),
                    "ping_error": (ping or {}).get("error") if ping else None,
                    "model_type": getattr(r, "model_type", None) or "llm",
                    "supports_tools": getattr(r, "supports_tools", None),
                    "tool_transport": _tool_transport_view(r, visible),
                    "baa_on_file": bool(getattr(r, "baa_on_file", False)),   # `B2417`
                    "locality": _route_locality(r.base_url),   # `B2420`: the one classifier
                    "endpoint_kind": kind,
                    "category": _classify_endpoint(base, kind),
                    "model_refresh_mode": _endpoint_refresh_mode(r, kind),
                    "model_refresh_interval": getattr(r, "model_refresh_interval", None),
                    "model_refresh_timeout": getattr(r, "model_refresh_timeout", None),
                })
            if upgraded_legacy_pins:
                db.commit()
                _invalidate_models_cache()
            return results
        finally:
            db.close()

    @router.post("/model-endpoints")
    def create_model_endpoint(
        request: Request,
        name: str = Form(""),
        base_url: str = Form(...),
        api_key: str = Form(""),
        skip_probe: str = Form("false"),
        require_models: str = Form("false"),
        model_type: str = Form("llm"),
        endpoint_kind: str = Form("auto"),
        model_refresh_mode: str = Form(""),
        model_refresh_interval: str = Form(""),
        model_refresh_timeout: str = Form(""),
        supports_tools: str = Form(""),  # "true"/"false"/"" (unknown)
        pinned_models: str = Form(""),  # admin-pinned IDs: list/JSON/comma/newline
        container_local: str = Form("false"),
        # Default `shared=true` → endpoints are visible to all users (the
        # app's historical behaviour). Admins can pass `shared=false` to
        # scope a new endpoint to their own account only.
        shared: str = Form("true"),
    ):
        require_operator(request)
        base_url = _normalize_base(base_url)
        if not base_url:
            raise HTTPException(400, "Base URL is required")
        # Resolve hostname via Tailscale if DNS fails
        from src.endpoint_resolver import resolve_url
        base_url = resolve_url(base_url)
        # In Docker, manually added loopback URLs usually point at a host-local
        # server. Forge local serves are launched inside Pantheon itself, so
        # keep those container-local when the frontend marks them as such.
        base_url = _rewrite_loopback_for_docker(base_url, container_local=_truthy(container_local))

        # Auto-generate name from URL if not provided
        if not name.strip():
            name = base_url.replace("http://", "").replace("https://", "").split("/")[0]

        requested_kind = _normalize_endpoint_kind(endpoint_kind)
        refresh_mode = _normalize_endpoint_refresh_mode(model_refresh_mode, requested_kind, base_url)
        refresh_interval = _parse_positive_int(model_refresh_interval, minimum=30, maximum=86400)
        refresh_timeout = _parse_positive_int(model_refresh_timeout, minimum=1, maximum=60)
        require_model_list = _truthy(require_models)
        should_probe = (
            require_model_list or requested_kind in ("api", "proxy") or not _truthy(skip_probe)
        )
        explicit_timeout = _explicit_model_list_timeout(base_url, requested_kind, refresh_timeout)

        # Dedupe: if an endpoint with the same base_url already exists and
        # is reachable by the caller (shared or owned by them), return it
        # instead of creating a duplicate row. Fixes "Scan for Servers"
        # re-adding manually-added endpoints under their host:port name.
        from src.auth_helpers import get_current_user as _gcu_dedup
        _caller = _gcu_dedup(request) or None
        _incoming_api_key = api_key.strip()
        _db_dedup = SessionLocal()
        try:
            _same_url_rows = (
                _db_dedup.query(ModelEndpoint)
                .filter(ModelEndpoint.base_url == base_url)
                .filter((ModelEndpoint.owner.is_(None)) | (ModelEndpoint.owner == _caller))
                .order_by(ModelEndpoint.owner.desc())  # prefer owned over shared
                .all()
            )
            existing = None
            _empty_key_existing = None
            for _candidate in _same_url_rows:
                _candidate_key = (getattr(_candidate, "api_key", None) or "").strip()
                if _candidate_key == _incoming_api_key:
                    existing = _candidate
                    break
                if _incoming_api_key and not _candidate_key and _empty_key_existing is None:
                    _empty_key_existing = _candidate
            if existing is None and _incoming_api_key and _empty_key_existing is not None:
                existing = _empty_key_existing
            if existing:
                changed = False
                # Persist any incoming pinned IDs onto the existing row. An
                # empty/omitted form field must not wipe previously pinned IDs.
                _incoming_pinned = _normalize_model_ids(pinned_models)
                if _incoming_pinned:
                    _merged_pinned = _merge_model_ids(
                        _normalize_model_ids(getattr(existing, "pinned_models", None)),
                        _incoming_pinned,
                    )
                    existing.pinned_models = json.dumps(_merged_pinned) if _merged_pinned else None
                    changed = True
                existing_kind_for_probe = requested_kind if requested_kind != "auto" else _effective_endpoint_kind(existing, base_url)
                if requested_kind != "auto" and _endpoint_kind(existing) == "auto":
                    existing.endpoint_kind = requested_kind
                    changed = True
                if model_refresh_mode or (requested_kind == "proxy" and _endpoint_refresh_mode(existing, requested_kind) != refresh_mode):
                    existing.model_refresh_mode = refresh_mode
                    changed = True
                if refresh_interval is not None:
                    existing.model_refresh_interval = refresh_interval
                    changed = True
                if refresh_timeout is not None:
                    existing.model_refresh_timeout = refresh_timeout
                    changed = True
                incoming_model_type = (model_type or "").strip() or "llm"
                if incoming_model_type and (getattr(existing, "model_type", None) or "llm") != incoming_model_type:
                    existing.model_type = incoming_model_type
                    changed = True
                if api_key.strip() and not existing.api_key:
                    existing.api_key = api_key.strip()
                    changed = True
                # Keep duplicate endpoint registration cheap. This path is hit
                # by Forge/browser auto-register flows and can run while the
                # user is sending a chat message. Probing a stale LAN endpoint
                # here used to hold the request open for tens of seconds and
                # contend with session creation, making "send" feel blocked.
                # Explicit "require models" calls still probe; normal refresh
                # belongs to /model-endpoints/{id}/models or /probe.
                if require_model_list:
                    _outcome: Dict[str, Any] = {}
                    probed_models = _probe_endpoint(
                        base_url,
                        (api_key.strip() or existing.api_key or None),
                        timeout=_explicit_model_list_timeout(base_url, existing_kind_for_probe, refresh_timeout),
                        outcome=_outcome,
                    )
                    if _store_listing(existing, probed_models, _outcome):   # `D-2026-10-07-02` §1
                        changed = True
                if changed:
                    _db_dedup.commit()
                    _invalidate_models_cache()
                    _local_probe_cache["data"] = None
                _existing_pinned = _normalize_model_ids(getattr(existing, "pinned_models", None))
                existing_kind = _effective_endpoint_kind(existing, existing.base_url)
                # `D-2026-10-07-02` §1: what it offers — listed names only —
                # and "online" only when it has listed something.
                _existing_offered = offered_models(existing)
                if require_model_list and not _existing_offered:
                    raise HTTPException(400, _model_endpoint_error_message(base_url, {}))
                return {
                    "id": existing.id,
                    "name": existing.name,
                    "base_url": existing.base_url,
                    "has_key": bool(existing.api_key),
                    "api_key_fingerprint": _api_key_fingerprint(existing.api_key),
                    "models": _existing_offered,
                    "pinned_models": _existing_pinned,
                    "online": bool(_existing_offered),
                    "status": "online" if _existing_offered else "offline",
                    "existing": True,
                    "endpoint_kind": existing_kind,
                    "category": _classify_endpoint(existing.base_url, existing_kind),
                }
        finally:
            _db_dedup.close()

        _create_outcome: Dict[str, Any] = {}
        model_ids = (_probe_endpoint(base_url, api_key.strip() or None, timeout=explicit_timeout,
                                     outcome=_create_outcome) if should_probe else [])
        ping = {"reachable": False, "error": None}
        if (should_probe or requested_kind in ("api", "proxy")) and not model_ids:
            ping = _ping_endpoint(base_url, api_key.strip() or None, timeout=min(explicit_timeout, 10.0))
        if require_model_list and not model_ids:
            raise HTTPException(400, _model_endpoint_error_message(base_url, ping))

        ep_id = str(uuid.uuid4())[:8]
        db = SessionLocal()
        try:
            _st = _parse_supports_tools(supports_tools or None)
            _pinned = _normalize_model_ids(pinned_models)
            # Stamp owner so the picker only shows this endpoint to the admin
            # who added it. Pass `shared=true` to mark it null-owner (visible
            # to all users), preserving the pre-fix "everyone sees everything"
            # behaviour for endpoints the admin explicitly intends to share.
            from src.auth_helpers import get_current_user as _gcu
            _shared_flag = request_flag(shared)  # `B97`
            _owner_val = None if _shared_flag else (_gcu(request) or None)
            ep = ModelEndpoint(
                id=ep_id,
                name=name.strip(),
                base_url=base_url,
                api_key=api_key.strip() or None,
                is_enabled=True,
                model_type=model_type.strip() if model_type else "llm",
                endpoint_kind=requested_kind,
                model_refresh_mode=refresh_mode,
                model_refresh_interval=refresh_interval,
                model_refresh_timeout=refresh_timeout,
                cached_models=json.dumps(model_ids) if model_ids else None,
                pinned_models=json.dumps(_pinned) if _pinned else None,
                supports_tools=_st,
                owner=_owner_val,
            )
            db.add(ep)
            db.commit()
            audit_context.about(endpoint_id=ep.id)   # `B2745`
            if should_probe:
                _store_listing(ep, model_ids, _create_outcome)   # the line's reason
            # Auto-set as default chat endpoint when none is usable yet — either
            # nothing is configured, or the configured default points at an
            # endpoint that is now missing/disabled (#3586). Seed the first CHAT
            # model (not raw model_ids[0]) so we don't pin the global default to
            # an embedding/tts/etc. entry a provider happens to list first.
            settings = _load_settings()
            enabled_ids = {
                e.id
                for e in db.query(ModelEndpoint).filter(
                    ModelEndpoint.is_enabled == True  # noqa: E712
                ).all()
            }
            current_default_id = settings.get("default_endpoint_id") or ""
            current_default_ep = None
            if current_default_id:
                current_default_ep = db.query(ModelEndpoint).filter(
                    ModelEndpoint.id == current_default_id
                ).first()
            if _default_endpoint_needs_assignment(
                current_default_id,
                enabled_ids,
                current_default_endpoint=current_default_ep,
                current_default_model=settings.get("default_model") or "",
            ):
                from src.endpoint_resolver import _first_chat_model
                settings["default_endpoint_id"] = ep.id
                settings["default_model"] = _first_chat_model(model_ids) or ""
                _save_settings(settings)
            _invalidate_models_cache()
            _local_probe_cache["data"] = None
        finally:
            db.close()

        # Return immediately — probing happens via the separate /probe SSE endpoint
        # `D-2026-10-07-02` §1: `models` is what the endpoint listed — a
        # pinned name it did not list is stored, not offered, and does not
        # make the endpoint "online".
        _listed = set(model_ids or [])
        _offered = [m for m in _merge_model_ids(model_ids, _pinned) if m in _listed]
        return {
            "id": ep_id,
            "name": name.strip(),
            "base_url": base_url,
            "has_key": bool(api_key.strip()),
            "api_key_fingerprint": _api_key_fingerprint(api_key),
            "models": _offered,
            "pinned_models": _pinned,
            "online": bool(model_ids) or bool(ping.get("reachable")),
            "status": "online" if model_ids else ("loading" if ping.get("loading") else ("empty" if ping.get("reachable") else "offline")),
            "ping_error": ping.get("error") if ping else None,
            "endpoint_kind": requested_kind,
            "category": _classify_endpoint(base_url, requested_kind),
        }

    @router.post("/model-endpoints/test")
    def test_model_endpoint(
        request: Request,
        base_url: str = Form(...),
        api_key: str = Form(""),
        endpoint_kind: str = Form("auto"),
        model_refresh_timeout: str = Form(""),
    ):
        require_operator(request)
        base_url = _normalize_base(base_url)
        if not base_url:
            raise HTTPException(400, "Base URL is required")
        from src.endpoint_resolver import resolve_url
        base_url = resolve_url(base_url)
        base_url = _rewrite_loopback_for_docker(base_url)
        requested_kind = _normalize_endpoint_kind(endpoint_kind)
        configured_timeout = _parse_positive_int(model_refresh_timeout, minimum=1, maximum=60)
        probe_timeout = _explicit_model_list_timeout(base_url, requested_kind, configured_timeout)
        models = _probe_endpoint(base_url, api_key.strip() or None, timeout=probe_timeout)
        ping = {"reachable": True, "error": None} if models else _ping_endpoint(base_url, api_key.strip() or None, timeout=min(probe_timeout, 10.0))
        return {
            "base_url": base_url,
            "online": bool(models) or bool(ping.get("reachable")),
            "status": "online" if models else ("loading" if ping.get("loading") else ("empty" if ping.get("reachable") else "offline")),
            "ping_error": ping.get("error") if ping else None,
            "models": models,
            "count": len(models),
            "endpoint_kind": requested_kind,
            "category": _classify_endpoint(base_url, requested_kind),
        }

    @router.get("/model-endpoints/{ep_id}/probe")
    def probe_endpoint_models(ep_id: str, request: Request):
        """Re-probe all models on an endpoint. Updates hidden_models and streams SSE results."""
        require_operator(request)
        db = SessionLocal()
        try:
            ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
            if not ep:
                raise HTTPException(404, "Endpoint not found")
            ep_data = {"id": ep.id, "name": ep.name, "base_url": ep.base_url, "api_key": ep.api_key}
        finally:
            db.close()

        base = _normalize_base(ep_data["base_url"])
        _outcome: Dict[str, Any] = {}
        all_models = _probe_endpoint(base, ep_data["api_key"], outcome=_outcome)
        chat_models = [m for m in all_models if _is_chat_model(m)]
        skipped = len(all_models) - len(chat_models)

        def _stream():
            yield f"data: {json.dumps({'type': 'probe_start', 'endpoint': ep_data['name'], 'model_count': len(chat_models), 'skipped': skipped})}\n\n"
            failed = []
            ok_count = 0
            for mid in chat_models:
                result = _probe_single_model(base, ep_data["api_key"], mid, timeout=8)
                result["model"] = mid
                result["type"] = "probe_result"
                result["endpoint"] = ep_data["name"]
                if result["status"] == "ok":
                    ok_count += 1
                else:
                    failed.append(mid)
                yield f"data: {json.dumps(result)}\n\n"

            # Update hidden_models and cached_models in DB
            db2 = SessionLocal()
            try:
                ep_obj = db2.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
                if ep_obj:
                    ep_obj.hidden_models = json.dumps(failed) if failed else None
                    _store_listing(ep_obj, all_models, _outcome)   # `D-2026-10-07-02` §1
                    db2.commit()
            finally:
                db2.close()
            _invalidate_models_cache()

            yield f"data: {json.dumps({'type': 'probe_done', 'total': len(all_models), 'ok': ok_count, 'hidden': len(failed)})}\n\n"

        return StreamingResponse(_stream(), media_type="text/event-stream")

    @router.get("/model-endpoints/{ep_id}/models")
    def list_endpoint_models(
        ep_id: str,
        request: Request,
        response: Response,
        refresh: bool = False,
        refresh_timeout: Optional[int] = Query(None, ge=1, le=60),
    ):
        """List all discovered models for an endpoint with hidden/visible state.

        `B683`: whoever runs the instance sees every model and its state, as
        before; anyone else signed in sees, of an endpoint they may use, the
        models it offers that they may use (`_person_endpoint_scope`)."""
        owner, allowed = _person_endpoint_scope(request)
        db = SessionLocal()
        try:
            q = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id)
            if owner is not None:
                q = owner_filter(q.filter(ModelEndpoint.is_enabled == True),  # noqa: E712
                                 ModelEndpoint, owner)
            ep = q.first()
            if not ep:
                raise HTTPException(404, "Endpoint not found")
            if owner is not None:
                base = _normalize_base(ep.base_url)
                kind = _effective_endpoint_kind(ep, base)
                requires_pinning = _picker_requires_pinning(base, kind)
                return [
                    {"id": m, "display": m.split("/")[-1], "is_hidden": False,
                     "is_pinned": False, "is_listed": True,
                     "picker_requires_pinning": requires_pinning}
                    for m in offered_models(ep) if allowed is None or m in allowed
                ]
            hidden = _hidden_model_ids(ep)
            all_models = _cached_model_ids(ep)
            base = _normalize_base(ep.base_url)
            kind = _effective_endpoint_kind(ep, base)
            picker_requires_pinning = _picker_requires_pinning(base, kind)
            if refresh:
                category = _classify_endpoint(base, kind)
                timeout = _manual_refresh_timeout(ep, category, refresh_timeout)
                _outcome: Dict[str, Any] = {}
                try:
                    probed = _probe_endpoint(base, _listing_key(ep), timeout=timeout, outcome=_outcome)
                except Exception as exc:
                    logger.warning("Manual model refresh failed for endpoint %s at %s: %s", ep_id, base, exc)
                    probed, _outcome = [], {"error": str(exc)[:160]}
                # `D-2026-10-07-02` §1: the listing's answer, or nothing.
                # "kept cached models" is what kept a dead endpoint's names on
                # offer.
                if _store_listing(ep, probed, _outcome):
                    db.commit()
                    _invalidate_models_cache()
                all_models = _cached_model_ids(ep)
                if probed:
                    response.headers["X-Model-Refresh-Status"] = "refreshed"
                    response.headers["X-Model-Refresh-Count"] = str(len(probed))
                else:
                    response.headers["X-Model-Refresh-Status"] = "failed"
                    response.headers["X-Model-Refresh-Warning"] = endpoint_down_line(ep)
            _, pinned = _picker_models_for_endpoint(ep, base, kind)
            pinned_set = set(pinned)
            listed_set = set(all_models)
            # `B2476`: each model's own generation settings, for the admin's row.
            from src.model_settings import parse_stored as _parse_model_settings
            model_settings = _parse_model_settings(getattr(ep, "model_settings", None))
            return [
                {
                    "id": m,
                    "display": m.split("/")[-1],
                    "settings": model_settings.get(m, {}),
                    "is_hidden": m in hidden,
                    "is_pinned": m in pinned_set,
                    # `D-2026-10-07-02` §1. A pinned name the endpoint did not
                    # list stays the admin's choice and is shown here so it
                    # can be unpinned — marked, because nothing offers it.
                    "is_listed": m in listed_set,
                    "picker_requires_pinning": picker_requires_pinning,
                }
                for m in _merge_model_ids(all_models, pinned)
            ]
        finally:
            db.close()

    @router.patch("/model-endpoints/{ep_id}/models")
    async def update_hidden_models(ep_id: str, request: Request):
        """Bulk update hidden and/or pinned model lists for an endpoint.

        Expects JSON body with optional keys:
          {"hidden": ["model-id-1", ...], "pinned_models": ["deploy-id", ...],
           "settings": {"model-id": {"temperature": 0.3, "top_p": 0.9}}}
        Each key is updated only when present, so callers can patch one list
        without clobbering the other. `B2476`: ``settings`` replaces the named
        models' generation settings and leaves the rest; ``null`` or ``{}``
        clears one. A bad value is refused by name before anything is written.
        """
        require_operator(request)

        # `B1223`: the endpoint is read, and its lists written, off the event
        # loop — first whether it is there (a missing one is a 404 before the
        # body is read, as it was), then the change.
        def _exists():
            db = SessionLocal()
            try:
                if not db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first():
                    raise HTTPException(404, "Endpoint not found")
            finally:
                db.close()
        await asyncio.to_thread(_exists)
        body = await request.json()

        def _db_work():
            db = SessionLocal()
            try:
                ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
                if not ep:
                    raise HTTPException(404, "Endpoint not found")
                if not isinstance(body, dict):
                    raise HTTPException(400, "Body must be a JSON object")
                # `B2476`. Validated first, so a refused value writes nothing.
                settings_patch = None
                if "settings" in body:
                    from src import model_settings as _ms
                    raw = body.get("settings")
                    if not isinstance(raw, dict):
                        raise HTTPException(400, "settings must be an object keyed by model id")
                    try:
                        settings_patch = {
                            str(m).strip(): (_ms.validate_entry(e) if e is not None else {})
                            for m, e in raw.items()}
                    except _ms.ModelSettingError as e:
                        raise HTTPException(400, str(e))
                    if any(not m for m in settings_patch):
                        raise HTTPException(400, "a model id cannot be empty")
                if "hidden" in body:
                    hidden = body.get("hidden")
                    if not isinstance(hidden, list):
                        raise HTTPException(400, "hidden must be a list of model IDs")
                    base = _normalize_base(ep.base_url)
                    kind = _effective_endpoint_kind(ep, base)
                    if _picker_requires_pinning(base, kind):
                        # Compatibility for older/admin UI paths that still submit
                        # the previous hide-list shape. API pickers are allow-lists:
                        # convert "unchecked models" into an explicit pinned list so
                        # Settings summary, /api/models, and chat agree.
                        selected = _visible_models(_cached_model_ids(ep), hidden, None)
                        ep.pinned_models = json.dumps(selected)
                        ep.hidden_models = None
                    else:
                        ep.hidden_models = json.dumps(hidden) if hidden else None
                # Accept either "pinned" or "pinned_models" for the manual IDs list.
                if "pinned_models" in body or "pinned" in body:
                    pinned = _normalize_model_ids(body.get("pinned_models", body.get("pinned")))
                    base = _normalize_base(ep.base_url)
                    kind = _effective_endpoint_kind(ep, base)
                    if _picker_requires_pinning(base, kind):
                        ep.pinned_models = json.dumps(pinned)
                        ep.hidden_models = None
                    else:
                        ep.pinned_models = json.dumps(pinned) if pinned else None
                ambiguous = []
                if settings_patch is not None:
                    from src import model_settings as _ms
                    stored = _ms.parse_stored(getattr(ep, "model_settings", None))
                    for m, entry in settings_patch.items():
                        if entry:
                            stored[m] = entry
                        else:
                            stored.pop(m, None)
                    ep.model_settings = json.dumps(stored, sort_keys=True) if stored else None
                    # Another endpoint on this address holding settings for the
                    # same model makes both ambiguous; neither applies, and
                    # this answer says which.
                    base_here = _normalize_base(ep.base_url).rstrip("/")
                    for other in db.query(ModelEndpoint).filter(ModelEndpoint.id != ep_id).all():
                        if _normalize_base(other.base_url).rstrip("/") != base_here:
                            continue
                        theirs = _ms.parse_stored(getattr(other, "model_settings", None))
                        ambiguous.extend(m for m in stored if m in theirs)
                db.commit()
                _invalidate_models_cache()
                if settings_patch is not None:
                    from src import model_settings as _ms
                    _ms.invalidate()
                hidden_count = len(json.loads(ep.hidden_models)) if ep.hidden_models else 0
                pinned_count = len(json.loads(ep.pinned_models)) if ep.pinned_models else 0
                out = {"id": ep_id, "hidden_count": hidden_count, "pinned_count": pinned_count}
                if settings_patch is not None:
                    out["settings"] = _ms.parse_stored(ep.model_settings)
                    out["ambiguous"] = sorted(set(ambiguous))
                return out
            finally:
                db.close()
        return await asyncio.to_thread(_db_work)

    @router.get("/default-chat")
    def get_default_chat(request: Request):
        # `B1479`, `D-2026-10-25-04` §2: defaults are defaults. A person's own
        # pick wins for them; with none, the admin's Default (Settings →
        # Default chat model, admin-only to set) is the platform's default.
        # One rule, `settings.get_user_setting_pair`, read here and by
        # `endpoint_resolver` alike — the `share_defaults_with_users` switch,
        # which only this route asked, is retired. What leaked before was an
        # admin's last composer pick; the Default is a setting an admin sets.
        from src.auth_helpers import get_current_user as _gcu
        from src.settings import get_user_setting_pair
        try:
            _user = _gcu(request) or ""
        except Exception:
            _user = ""
        settings = _load_settings()
        _is_admin = False
        try:
            auth_mgr = getattr(request.app.state, "auth_manager", None)
            if _user and auth_mgr is not None and getattr(auth_mgr, "is_admin", None):
                _is_admin = bool(auth_mgr.is_admin(_user))
        except Exception:
            _is_admin = False
        ep_id, model = get_user_setting_pair("default_endpoint_id", "default_model",
                                             "" if _is_admin else _user, settings)
        # A model the person's privileges do not allow is not their default.
        if model and _user and not _is_admin:
            try:
                from routes.chat_helpers import _allowed_models_for_request
                _allowed = _allowed_models_for_request(request)
            except Exception:
                _allowed = None
            if _allowed is not None and model not in _allowed:
                return {"endpoint_id": "", "endpoint_url": "", "model": "",
                        "reason": f"{model} isn't one of the models you may use. Pick one in the model menu."}
        db = SessionLocal()
        try:
            ep = None
            if ep_id:
                ep_q = db.query(ModelEndpoint).filter(
                    ModelEndpoint.id == ep_id, ModelEndpoint.is_enabled == True
                )
                # Honor the same owner-scope rule as /api/models — a per-user
                # default that points at an endpoint owned by a different user
                # mustn't silently resolve. Admins are exempt (they manage the
                # global pool).
                if _user and not _is_admin:
                    ep_q = owner_filter(ep_q, ModelEndpoint, _user)
                ep = ep_q.first()
            # `D-2026-10-07-02` §1. A saved default is used only while its
            # endpoint lists it; otherwise this says why (`reason`) and offers
            # no model, so the composer shows "Select model" and a send says
            # the sentence — instead of opening a chat on a model nothing
            # listed, or quietly on another one.
            if ep_id and ep is None:
                return {"endpoint_id": "", "endpoint_url": "", "model": "",
                        "reason": unusable_model_sentence(None, model)}
            if ep is not None and model:
                if model in offered_models(ep):
                    return {"endpoint_id": ep.id, "endpoint_url": build_chat_url(_normalize_base(ep.base_url)),
                            "model": model}
                return {"endpoint_id": ep.id, "endpoint_url": "", "model": "",
                        "reason": unusable_model_sentence(ep, model)}
            # Last resort: first enabled endpoint owned by THIS user. Do not
            # include null-owner/shared endpoints here: a brand-new user with
            # no explicit default should not auto-open a pending chat using an
            # existing shared/admin endpoint. Shared endpoints remain visible
            # in the picker and still work when explicitly selected/saved.
            # The first one that offers a model — a listed name, never one it
            # listed before it stopped answering.
            candidates = [ep] if ep is not None else []
            if not candidates:
                _last_q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
                if _user and not _is_admin:
                    _last_q = owner_filter(_last_q, ModelEndpoint, _user, include_shared=False)
                candidates = _last_q.all()
            if not candidates:
                return {"endpoint_id": "", "endpoint_url": "", "model": "", "reason": ""}
            for cand in candidates:
                offered = offered_models(cand)
                if offered:
                    return {"endpoint_id": cand.id,
                            "endpoint_url": build_chat_url(_normalize_base(cand.base_url)),
                            "model": offered[0]}
            first = candidates[0]
            return {"endpoint_id": first.id, "endpoint_url": "", "model": "",
                    "reason": unusable_model_sentence(first, "")}
        finally:
            db.close()

    class _BaaIn(BaseModel):
        baa_on_file: bool

    @router.put("/model-endpoints/{ep_id}/baa")
    def set_model_endpoint_baa(ep_id: str, body: _BaaIn, request: Request):
        """`B2417`. Whether this deployment has a BAA with the endpoint's
        provider. The admin's word, not the operator's: it decides where every
        user's labeled chats may send, so it has its own route and gate."""
        require_admin(request)
        db = SessionLocal()
        try:
            ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
            if not ep:
                raise HTTPException(404, "Endpoint not found")
            ep.baa_on_file = bool(body.baa_on_file)
            db.commit()
            return {"ok": True, "id": ep.id, "baa_on_file": bool(ep.baa_on_file)}
        finally:
            db.close()

    @router.patch("/model-endpoints/{ep_id}")
    async def toggle_model_endpoint(ep_id: str, request: Request):
        require_operator(request)
        # Optional JSON body for field-targeted updates. No body → toggle is_enabled (legacy behaviour).
        body: Dict[str, Any] = {}
        try:
            if int(request.headers.get("content-length") or 0) > 0:
                body = await request.json()
                if not isinstance(body, dict):
                    body = {}
        except Exception:
            body = {}

        def _db_work():
            db = SessionLocal()
            try:
                ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
                if not ep:
                    raise HTTPException(404, "Endpoint not found")
                if body:
                    if "supports_tools" in body:
                        # `P3-22`: one parser for the tri-state, shared with the
                        # create route, which used to accept spellings this one
                        # silently turned back into Auto.
                        ep.supports_tools = _parse_supports_tools(body["supports_tools"])
                    if "is_enabled" in body:
                        v_ie = body['is_enabled']
                        ep.is_enabled = request_flag(v_ie)  # `B97`
                    if "name" in body and isinstance(body["name"], str):
                        ep.name = body["name"].strip() or ep.name
                    if "model_type" in body and isinstance(body["model_type"], str):
                        ep.model_type = body["model_type"].strip() or ep.model_type
                    if "pinned_models" in body:
                        _pinned = _normalize_model_ids(body["pinned_models"])
                        _base_for_pins = _normalize_base(ep.base_url)
                        _kind_for_pins = _effective_endpoint_kind(ep, _base_for_pins)
                        if _picker_requires_pinning(_base_for_pins, _kind_for_pins):
                            ep.pinned_models = json.dumps(_pinned)
                            ep.hidden_models = None
                        else:
                            ep.pinned_models = json.dumps(_pinned) if _pinned else None
                    if "endpoint_kind" in body:
                        ep.endpoint_kind = _normalize_endpoint_kind(body.get("endpoint_kind"))
                    if "model_refresh_mode" in body:
                        ep.model_refresh_mode = _normalize_endpoint_refresh_mode(
                            body.get("model_refresh_mode"),
                            _endpoint_kind(ep),
                            ep.base_url,
                        )
                    if "model_refresh_interval" in body:
                        interval = _parse_positive_int(body.get("model_refresh_interval"), minimum=30, maximum=86400)
                        ep.model_refresh_interval = interval
                    if "model_refresh_timeout" in body:
                        timeout = _parse_positive_int(body.get("model_refresh_timeout"), minimum=1, maximum=60)
                        ep.model_refresh_timeout = timeout
                    # Rotating an API key used to require DELETE+POST, which wiped
                    # endpoint_url/model from every session referencing the old base
                    # URL. Allow in-place updates so the admin can change the key
                    # (or correct a typo'd base URL) without nuking session state.
                    if "api_key" in body and isinstance(body["api_key"], str):
                        _new_key = body["api_key"].strip()
                        # Empty string means "clear it" (e.g. local Ollama no longer needs a key).
                        ep.api_key = _new_key or None
                    if "base_url" in body and isinstance(body["base_url"], str):
                        _new_base = body["base_url"].strip().rstrip("/")
                        for _suffix in ("/models", "/chat/completions", "/completions", "/v1/messages"):
                            if _new_base.endswith(_suffix):
                                _new_base = _new_base[: -len(_suffix)].rstrip("/")
                        _new_base = _normalize_base(_new_base)
                        if _new_base:
                            ep.base_url = _new_base
                else:
                    ep.is_enabled = not ep.is_enabled
                db.commit()
                _invalidate_models_cache()
                from src import model_request_rules
                model_request_rules.forget()   # `B2941`: it may be another server now
                _local_probe_cache["data"] = None
                return {
                    "id": ep.id,
                    "is_enabled": ep.is_enabled,
                    "supports_tools": ep.supports_tools,
                    "name": ep.name,
                    "model_type": ep.model_type,
                    "base_url": ep.base_url,
                    "pinned_models": _normalize_model_ids(getattr(ep, "pinned_models", None)),
                    "endpoint_kind": getattr(ep, "endpoint_kind", None) or "auto",
                    "model_refresh_mode": getattr(ep, "model_refresh_mode", None) or "auto",
                    "model_refresh_interval": getattr(ep, "model_refresh_interval", None),
                    "model_refresh_timeout": getattr(ep, "model_refresh_timeout", None),
                }
            finally:
                db.close()
        # `B1223`: its database work runs off the event loop.
        return await asyncio.to_thread(_db_work)

    def _settings_using_endpoint(ep_id: str) -> list:
        """Return human-readable labels for settings that reference this endpoint."""
        return _endpoint_settings_using_endpoint(_load_settings(), ep_id, include_speech=True)

    def _clear_settings_for_endpoint(ep_id: str) -> list:
        """Clear all settings that reference this endpoint. Returns list of cleared labels."""
        settings = _load_settings()
        cleared = _clear_endpoint_settings_for_endpoint(settings, ep_id, include_speech=True)
        if cleared:
            _save_settings(settings)
        return cleared

    def _clear_user_prefs_for_endpoint(ep_id: str) -> int:
        """Clear per-user endpoint selections and fallback chains."""
        try:
            from routes.prefs_routes import _load as _load_prefs, _save as _save_prefs
            all_prefs = _load_prefs()
            cleared_users = _clear_user_pref_endpoint_refs(all_prefs, ep_id)
            if cleared_users:
                _save_prefs(all_prefs)
            return cleared_users
        except Exception as e:
            logger.warning("Failed to clear user prefs for endpoint %s: %s", ep_id, e)
            return 0

    def _session_uses_endpoint_url(session_url: str, base_url: str) -> bool:
        if not session_url or not base_url:
            return False
        sess = session_url.rstrip("/")
        base = _normalize_base(base_url).rstrip("/")
        variants = {
            base,
            base + "/chat/completions",
            build_chat_url(base).rstrip("/"),
        }
        return sess in variants or sess.startswith(base + "/")

    def _clear_sessions_for_endpoint(db, base_url: str) -> int:
        """Drop stored auth for sessions using an endpoint being deleted.

        Keep the session's endpoint URL and model intact. If the admin is
        replacing an endpoint with the same URL, clearing those fields leaves
        the UI looking selected while chat requests arrive with an empty model.
        The chat-time orphan guard still clears truly dead endpoints when no
        matching enabled endpoint exists.
        """
        cleared = 0
        rows = db.query(DbSession).filter(DbSession.endpoint_url.isnot(None)).all()
        for row in rows:
            if _session_uses_endpoint_url(row.endpoint_url or "", base_url):
                row.headers = {}
                row.updated_at = utcnow_naive()
                cleared += 1
        return cleared

    def _clear_loaded_sessions_for_endpoint(base_url: str) -> int:
        try:
            from src.ai_interaction import get_session_manager
            manager = get_session_manager()
        except Exception:
            manager = None
        if not manager:
            return 0
        cleared = 0
        try:
            for sess in list(getattr(manager, "sessions", {}).values()):
                if _session_uses_endpoint_url(getattr(sess, "endpoint_url", "") or "", base_url):
                    sess.headers = {}
                    cleared += 1
        except Exception:
            return cleared
        return cleared

    @router.get("/model-endpoints/{ep_id}/dependents")
    def get_endpoint_dependents(ep_id: str, request: Request):
        """Check which settings depend on this endpoint.

        `B683`: the operator tier. The map had it `power-user`, beside the
        list; its one caller is the confirmation before
        `DELETE /api/model-endpoints/{id}` (`admin.js`), which is the operator's,
        and what it reads is the instance's settings, not the person's."""
        require_operator(request)
        return {"dependents": _settings_using_endpoint(ep_id)}

    @router.delete("/model-endpoints/{ep_id}")
    def delete_model_endpoint(ep_id: str, request: Request,
                              expected_cookbook_serve_session_id: Optional[str] = None):
        """Delete an endpoint and clear everything that names it.

        `B1928`: the Forge's scheduled stop names the serve it stopped in
        `expected_cookbook_serve_session_id`. Then only a Forge-registered row
        (`local-…`, `img-…`) that serve still owns is deleted, and the ownership
        is asked in the DELETE itself; anything else answers 409 and changes
        nothing, a setting that names the row included. Without it, as before."""
        require_operator(request)
        expected_owner = expected_cookbook_serve_session_id
        db = SessionLocal()
        try:
            ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
            if not ep:
                raise HTTPException(404, "Endpoint not found")
            if expected_owner is not None:
                if not expected_owner or not ep_id.startswith(("local-", "img-")):
                    raise HTTPException(409, "Not an endpoint a Forge serve registered")
                removed = (db.query(ModelEndpoint)
                           .filter(ModelEndpoint.id == ep_id,
                                   ModelEndpoint.cookbook_serve_session_id == expected_owner)
                           .delete(synchronize_session=False))
                if not removed:
                    db.rollback()
                    raise HTTPException(409, "The endpoint belongs to another Forge serve now")
            # Clean up any settings that reference this endpoint
            cleared = _clear_settings_for_endpoint(ep_id)
            cleared_user_preferences = _clear_user_prefs_for_endpoint(ep_id)
            cleared_sessions = _clear_sessions_for_endpoint(db, ep.base_url)
            cleared_loaded_sessions = _clear_loaded_sessions_for_endpoint(ep.base_url)
            auth_id = getattr(ep, "provider_auth_id", None)
            if expected_owner is None:
                db.delete(ep)   # the owner-checked DELETE above removed it otherwise
            cleared_provider_auth = _delete_orphaned_provider_auth(db, auth_id, exclude_ep_id=ep_id)
            db.commit()
            _invalidate_models_cache()
            _local_probe_cache["data"] = None
            return {
                "deleted": True,
                "cleared_settings": cleared,
                "cleared_user_preferences": cleared_user_preferences,
                "cleared_sessions": cleared_sessions,
                "cleared_loaded_sessions": cleared_loaded_sessions,
                "cleared_provider_auth": cleared_provider_auth,
            }
        finally:
            db.close()

    # ── Tool management ──

    @router.get("/tools")
    def list_tools():
        """List all available tools with their enabled/disabled status."""
        from src.agent_tools import TOOL_TAGS
        settings = _load_settings()
        disabled = set(settings.get("disabled_tools", []))
        tools = []
        for tag in sorted(TOOL_TAGS):
            tools.append({"id": tag, "enabled": tag not in disabled})
        return {"tools": tools}

    class ToolsUpdate(BaseModel):
        disabled: list = []

    @router.post("/tools")
    def update_tools(body: ToolsUpdate, request: Request):
        """Update which tools are disabled."""
        require_operator(request)
        settings = _load_settings()
        settings["disabled_tools"] = body.disabled
        _save_settings(settings)
        return {"ok": True, "disabled": body.disabled}

    return router
