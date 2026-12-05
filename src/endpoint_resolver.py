# SPDX-License-Identifier: AGPL-3.0-or-later
# src/endpoint_resolver.py
"""Unified endpoint resolution for all backend services.

Consolidates the 4+ copies of normalize_base / resolve_endpoint logic into one place.
"""

import json
import ipaddress
import logging
import socket
import subprocess
from typing import Optional, Tuple, Dict
from urllib.parse import urlparse, urlunparse

from core.database import SessionLocal, ModelEndpoint
from src.llm_core import _detect_provider, _host_match, _is_kimi_code_url, KIMI_CODE_USER_AGENT, _ollama_api_root
from src.local_hosts import DOCKER_HOST_NAMES, LOCAL_ENDPOINT_NAMES, LOOPBACK_NAMES

logger = logging.getLogger(__name__)

# Model-name substrings that are NOT chat/generation models. When an endpoint
# has no explicit model configured we pick the first CHAT model from its list —
# never an embedding/tts/etc. (an OpenAI-style endpoint often lists
# `text-embedding-ada-002` first, which silently broke email-summarize and
# other resolve_endpoint callers with "Cannot reach model").
_NON_CHAT_MODEL = (
    "text-embedding", "embedding", "tts-", "whisper", "dall-e",
    "moderation", "rerank", "reranker", "clip", "stable-diffusion",
)


def endpoint_cost_tracked(url: str, endpoint_kind: Optional[str] = None) -> bool:
    """Return whether token cost should be tracked for a concrete route.

    This is intentionally a non-secret route classification.  It mirrors the
    frontend's local/subscription exclusions without exposing endpoint URLs to
    message metadata.
    """

    try:
        parsed = urlparse(url or "")
        host = (parsed.hostname or "").lower().rstrip(".")
        path = (parsed.path or "").rstrip("/")
    except Exception:
        return False
    if not host:
        return False
    if host == "chatgpt.com" and (
        path == "/backend-api/codex" or path.startswith("/backend-api/codex/")
    ):
        return False
    kind = str(endpoint_kind or "auto").strip().lower()
    if kind == "local":
        return False
    if kind in {"api", "proxy"}:
        return True
    if host in LOCAL_ENDPOINT_NAMES or host.endswith(".local"):
        return False
    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global
    except ValueError:
        pass
    if "." not in host:
        return False
    return True


def _first_chat_model(models) -> Optional[str]:
    """First model that isn't an embedding/tts/etc.; falls back to models[0]."""
    for m in (models or []):
        if not any(p in str(m).lower() for p in _NON_CHAT_MODEL):
            return m
    return (models[0] if models else None)


def _endpoint_cached_models(ep) -> list:
    """Return cached model ids from the current or legacy endpoint field."""
    raw = getattr(ep, "cached_models", None) or getattr(ep, "models", None)
    if not raw:
        return []
    try:
        models = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    return models if isinstance(models, list) else []


def _endpoint_pinned_models(ep) -> list:
    raw = getattr(ep, "pinned_models", None)
    if not raw:
        return []
    try:
        models = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return []
    return models if isinstance(models, list) else []


def _is_mlx_deepseek_v4_repo_id(model_id: str) -> bool:
    return "mlx-community/deepseek-v4" in str(model_id or "").lower()


def _is_mlx_deepseek_v4_shim_id(model_id: str) -> bool:
    return "/.cache/pantheon/mlx-shims/deepseek-v4" in str(model_id or "").lower()


def _filter_mlx_deepseek_v4_repo_when_shimmed(model_ids) -> list:
    ids = list(model_ids or [])
    has_shim = any(_is_mlx_deepseek_v4_shim_id(m) for m in ids)
    if not has_shim:
        return ids
    return [m for m in ids if not _is_mlx_deepseek_v4_repo_id(m)]


def _endpoint_hidden_models(ep) -> set:
    """Model ids the admin disabled on this endpoint (the UI's hidden list)."""
    raw = getattr(ep, "hidden_models", None)
    if not raw:
        return set()
    try:
        hidden = json.loads(raw) if isinstance(raw, str) else raw
    except Exception:
        return set()
    return set(hidden) if isinstance(hidden, list) else set()


def _endpoint_enabled_models(ep) -> list:
    """Cached models minus the ones disabled on the endpoint, order preserved.

    The auto-pick fallback must never select a model the user disabled — a
    Groq endpoint can list 16 models with only 1 enabled, and picking the
    raw first one resolves to a model that 400s ("requires terms acceptance").

    `D-2026-10-07-02` §1 (`B1259`): only what the endpoint's latest listing
    named (`cached_models`, emptied when a listing fails —
    `routes/model_routes._store_listing`). Pinned names used to be merged in
    whether or not the endpoint listed them; now a pinned name counts only as
    the Forge's MLX shim path, which is on disk and served under that path.
    """
    hidden = _endpoint_hidden_models(ep)
    merged = []
    seen = set()
    on_disk = [m for m in _endpoint_pinned_models(ep) if _is_mlx_deepseek_v4_shim_id(m)]
    for m in [*_endpoint_cached_models(ep), *on_disk]:
        if not isinstance(m, str) or not m or m in seen:
            continue
        seen.add(m)
        merged.append(m)
    merged = _filter_mlx_deepseek_v4_repo_when_shimmed(merged)
    return [m for m in merged if m not in hidden]


class NoUsableModel(RuntimeError):
    """`D-2026-10-07-02` §1. A run that has no model an endpoint lists right
    now. Its message is the one sentence the run records (what happened, then
    what to do) — the task's History shows it as written, not as
    `RuntimeError: …`."""


def endpoint_matches_url(ep, endpoint_url: str) -> bool:
    """Whether a chat/model URL (a session's or a task's) is `ep`'s.

    The one matcher: `routes/chat_routes._session_url_matches_endpoint` is this.
    """
    url = (endpoint_url or "").strip().rstrip("/")
    base = normalize_base(getattr(ep, "base_url", "") or "").rstrip("/")
    if not url or not base:
        return False
    variants = {base, base + "/chat/completions"}
    try:
        variants.add(build_chat_url(base).rstrip("/"))
    except Exception:
        pass
    return url in variants or url.startswith(base + "/")


def registered_endpoint_for_url(db, endpoint_url: str, owner: Optional[str] = None):
    """The enabled endpoint `owner` may use that `endpoint_url` belongs to, or
    ``None``.

    `B1818`. A URL that a request or a stored task names only says *which
    endpoint*. It is answered by that endpoint's row, found with the one matcher
    (`endpoint_matches_url`) among the rows `owner_filter` lets this person
    use, so a caller dials the row's own URL with the row's own credentials and
    a URL no such row answers to reaches nothing. When two rows match, the one
    with the longer base is the endpoint the URL names (`http://host/v1`, not
    `http://host`).
    """
    from src.auth_helpers import owner_filter

    url = endpoint_url.strip() if isinstance(endpoint_url, str) else ""
    if not url:
        return None
    query = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)  # noqa: E712
    best, best_length = None, -1
    for ep in owner_filter(query, ModelEndpoint, owner).all():
        if not endpoint_matches_url(ep, url):
            continue
        length = len(normalize_base(getattr(ep, "base_url", "") or "").rstrip("/"))
        if length > best_length:
            best, best_length = ep, length
    return best


NO_MODEL_FOR_RUN = "No model yet. An admin adds one in Settings → Added Models."


def usable_model_problem(endpoint_url: str, model: str, owner: Optional[str] = None,
                         *, then: str = "Pick another model for this task.",
                         unregistered_ok: bool = False, db=None) -> str:
    """`""` when an enabled endpoint the owner may use is at `endpoint_url` and
    lists `model` now; otherwise the sentence saying why it cannot run.

    `D-2026-10-07-02` §1: a task or a workflow step naming a model that is not
    currently enumerated is not used silently — its run records this. An
    endpoint that lists nothing is asked once (`ensure_listed`).
    """
    from routes.model_routes import offered_models, unusable_model_sentence

    model = (model or "").strip()
    if not model or not (endpoint_url or "").strip():
        return NO_MODEL_FOR_RUN
    # The caller's session when it has one (the scheduler's run), else ours.
    own = db is None
    db = SessionLocal() if own else db
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)  # noqa: E712
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        ep = next((cand for cand in q.all() if endpoint_matches_url(cand, endpoint_url)), None)
    finally:
        if own:
            db.close()
    if ep is None:
        # A chat the API made on the caller's own key and base URL
        # (`/v1/chat` with `api_key`) has no endpoint here to have listed it.
        return "" if unregistered_ok else unusable_model_sentence(None, model, then)
    listed = offered_models(ep) or ensure_listed(ep)
    if model in listed:
        return ""
    return unusable_model_sentence(ep, model, then, listed=listed)


def ensure_listed(ep) -> list:
    """`ep`'s enabled models; when it lists none, ask it once now.

    The listing is `routes/model_routes.relist_endpoint` — the one place an
    endpoint is asked and its answer stored (`Law 14`); it skips an endpoint
    whose listing failed within the last 30 s, so a dead one costs a run at
    most one ask. Imported here, at call time, because that module imports
    this one.
    """
    try:
        from routes.model_routes import relist_endpoint
        relist_endpoint(str(getattr(ep, "id", "") or ""), timeout=5.0)
        db = SessionLocal()
        try:
            fresh = db.query(ModelEndpoint).filter(ModelEndpoint.id == getattr(ep, "id", None)).first()
            return _endpoint_enabled_models(fresh) if fresh is not None else []
        finally:
            db.close()
    except Exception as e:
        logger.debug("Could not list endpoint %s: %s", getattr(ep, "id", "?"), e)
        return []


def resolve_endpoint_runtime(ep, owner: Optional[str] = None) -> Tuple[str, Optional[str]]:
    """Resolve a ModelEndpoint row to its runtime base URL and bearer/API key.

    Static-key providers use ``ModelEndpoint.api_key``. Session-backed providers
    store refreshable credentials in ProviderAuthSession and must resolve a
    current access token at call time.
    """
    base = normalize_base(getattr(ep, "base_url", "") or "")
    api_key = getattr(ep, "api_key", None)
    auth_id = getattr(ep, "provider_auth_id", None)
    if auth_id:
        from src.chatgpt_subscription import resolve_runtime_credentials

        creds = resolve_runtime_credentials(auth_id, owner=owner)
        base = normalize_base(creds.get("base_url") or base)
        api_key = creds.get("api_key")
    return base, api_key


# Cache for Tailscale hostname → IP resolution
_tailscale_cache: Dict[str, Optional[str]] = {}


def _resolve_tailscale_host(hostname: str) -> Optional[str]:
    """Try to resolve a hostname via 'tailscale status' if DNS fails."""
    if hostname in _tailscale_cache:
        return _tailscale_cache[hostname]

    # First check if normal DNS works
    try:
        socket.getaddrinfo(hostname, None, socket.AF_INET)
        _tailscale_cache[hostname] = None  # DNS works, no override needed
        return None
    except socket.gaierror:
        pass

    # DNS failed — try tailscale
    try:
        result = subprocess.run(
            ["tailscale", "status", "--json"],
            capture_output=True, text=True, timeout=5
        )
        if result.returncode == 0:
            import json as _json
            data = _json.loads(result.stdout)
            peers = data.get("Peer", {})
            for _id, peer in peers.items():
                peer_name = (peer.get("HostName") or "").lower()
                dns_name = (peer.get("DNSName") or "").split(".")[0].lower()
                if peer_name == hostname.lower() or dns_name == hostname.lower():
                    addrs = peer.get("TailscaleIPs", [])
                    if addrs:
                        ip = addrs[0]
                        logger.info(f"Resolved '{hostname}' via Tailscale → {ip}")
                        _tailscale_cache[hostname] = ip
                        return ip
    except Exception as e:
        logger.debug(f"Tailscale resolution failed for '{hostname}': {e}")

    _tailscale_cache[hostname] = None
    return None


def resolve_url(url: str) -> str:
    """If a URL's hostname can't be resolved via DNS, try Tailscale."""
    parsed = urlparse(url)
    hostname = parsed.hostname
    if not hostname:
        return url
    ip = _resolve_tailscale_host(hostname)
    if ip:
        # Replace hostname with IP in the URL
        netloc = ip
        if parsed.port:
            netloc = f"{ip}:{parsed.port}"
        return urlunparse(parsed._replace(netloc=netloc))
    return url


def normalize_base(url: str) -> str:
    """Strip known API path suffixes from a base URL."""
    url = (url or "").strip().rstrip("/")
    for suffix in ["/models", "/chat/completions", "/completions", "/v1/messages", "/responses"]:
        if url.endswith(suffix):
            url = url[: -len(suffix)].rstrip("/")
    for suffix in ["/chat", "/tags", "/generate"]:
        if url.endswith("/api" + suffix):
            url = url[: -len(suffix)].rstrip("/")
    return url


def _validated_endpoint_base(url: str) -> str:
    """Return a base URL that is safe for endpoint path appends."""
    base = (url or "").strip().rstrip("/")
    if "?" in base or "#" in base:
        raise ValueError("Endpoint base URL must not include query or fragment")
    return urlunparse(urlparse(base)._replace(query="", fragment="")).rstrip("/")


def _prepare_endpoint_base(base: str) -> str:
    base = _validated_endpoint_base(normalize_base(base))
    return _validated_endpoint_base(normalize_base(resolve_url(base)))


def _append_endpoint_path(base: str, suffix: str) -> str:
    parsed = urlparse(base)
    current = (parsed.path or "").rstrip("/")
    extra = "/" + suffix.lstrip("/")
    path = f"{current}{extra}" if current else extra
    return urlunparse(parsed._replace(path=path, query="", fragment=""))


def _anthropic_api_root(base: str) -> str:
    """Return Anthropic's API root, preserving /v1 for OpenAI-compatible APIs elsewhere."""
    base = (base or "").strip().rstrip("/")
    if _host_match(base, "anthropic.com") and base.endswith("/v1"):
        return base[:-3].rstrip("/")
    return base


# `B1750`. The API path each frontier provider serves its OpenAI-compatible
# routes under, for a base entered as the bare host (`https://api.x.ai`). The
# presets in the endpoint form carry these paths; a key pasted with the host
# alone used to land on `<host>/chat/completions`, which every one of these
# answers with a 404. Keyed on the exact host; `(path as entered, path to use)`
# pairs extend a partial path (Gemini's native `/v1beta`, OpenRouter's `/api`).
_FRONTIER_API_PATHS = {
    "api.openai.com": ("/v1", {}),
    "api.x.ai": ("/v1", {}),
    "api.mistral.ai": ("/v1", {}),
    "generativelanguage.googleapis.com": ("/v1beta/openai", {"/v1beta": "/v1beta/openai",
                                                               "/v1": "/v1beta/openai"}),
    "openrouter.ai": ("/api/v1", {"/api": "/api/v1"}),
    "api.groq.com": ("/openai/v1", {"/openai": "/openai/v1"}),
    "api.together.xyz": ("/v1", {}),
    "api.fireworks.ai": ("/inference/v1", {"/inference": "/inference/v1"}),
    "api.cerebras.ai": ("/v1", {}),
    "api.moonshot.ai": ("/v1", {}),
    "api.moonshot.cn": ("/v1", {}),
}


def frontier_api_base(base: str) -> str:
    """`base` with the provider's API path added when it was left off."""
    parsed = urlparse(base or "")
    host = (parsed.hostname or "").lower()
    known = _FRONTIER_API_PATHS.get(host)
    if not known:
        return base
    default, partial = known
    path = (parsed.path or "").rstrip("/")
    if not path:
        path = default
    elif path in partial:
        path = partial[path]
    else:
        return base
    return urlunparse(parsed._replace(path=path, query="", fragment="")).rstrip("/")


def build_chat_url(base: str) -> str:
    """Return the correct chat endpoint URL for a given base."""
    base = _prepare_endpoint_base(base)
    provider = _detect_provider(base)
    if provider == "anthropic":
        return _append_endpoint_path(_anthropic_api_root(base), "/v1/messages")
    if provider == "ollama":
        return _append_endpoint_path(_ollama_api_root(base), "/chat")
    if provider == "chatgpt-subscription":
        return _append_endpoint_path(base, "/responses")
    base = frontier_api_base(base)
    return _append_endpoint_path(base, "/chat/completions")


def build_models_url(base: str) -> Optional[str]:
    """Return the provider-specific model-list endpoint URL for a base.

    For OpenAI-compatible servers (LM Studio, llama.cpp, vLLM,
    text-generation-webui, etc.) the model list is exposed at ``/v1/models``.
    When the user-supplied base has no path — e.g. ``http://localhost:1234`` —
    we still need to land on ``/v1/models`` (issue #25); insert the ``/v1``
    segment only when the path is empty, leaving any explicit non-empty path
    untouched (so custom prefixes like ``/openai`` or ``/api/openai/v1`` keep
    their semantics).
    """
    base = _prepare_endpoint_base(base)
    provider = _detect_provider(base)
    if provider == "anthropic":
        return _append_endpoint_path(_anthropic_api_root(base), "/v1/models")
    if provider == "ollama":
        return _append_endpoint_path(_ollama_api_root(base), "/tags")
    if provider == "chatgpt-subscription":
        return None
    # Generic OpenAI-compatible fallback: local model servers with no explicit
    # path conventionally expose `/v1/models` (LM Studio, llama.cpp, vLLM).
    # For non-local unknown hosts, do not invent `/v1`; append `/models` to the
    # caller's base so look-alike provider hosts stay generic.
    base = frontier_api_base(base)
    parsed = urlparse(base)
    host = (parsed.hostname or "").lower()
    is_local = host in LOOPBACK_NAMES | DOCKER_HOST_NAMES
    uses_v1_models_by_default = is_local or host in {"api.deepseek.com", "api.openai.com"}
    if not parsed.path and uses_v1_models_by_default:
        base = _append_endpoint_path(base, "/v1")
    return _append_endpoint_path(base, "/models")


def build_headers(api_key: Optional[str], base: str) -> Dict[str, str]:
    """Build auth headers for an endpoint."""
    provider = _detect_provider(base)
    headers: Dict[str, str] = {}
    if provider == "anthropic":
        if api_key:
            headers["x-api-key"] = api_key
        headers["anthropic-version"] = "2023-06-01"
        return headers
    if provider == "copilot":
        from src.copilot import copilot_headers
        return copilot_headers(api_key)
    if provider == "chatgpt-subscription":
        from src.chatgpt_subscription import chatgpt_headers
        return chatgpt_headers(api_key)
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if provider == "openrouter":
        headers.setdefault("HTTP-Referer", "https://github.com/ImPanick/pantheon")
        headers.setdefault("X-OpenRouter-Title", "Pantheon")
    if _is_kimi_code_url(base):
        headers.setdefault("User-Agent", KIMI_CODE_USER_AGENT)
    return headers


def _configured_entry(setting_prefix: str, owner: Optional[str] = None,
                      *, has_fallback: bool = False) -> Tuple[str, str]:
    """`(endpoint_id, model)` the settings name for `setting_prefix`, or
    `("", "")`: its own pair; else, for task/research/auto-naming, the Utility
    model's; else — unless the caller brought its own fallback — the default
    chat model's. The one reading of that order (`Law 7`): `resolve_endpoint`
    dispatches on it and `configured_model_problem` says why it could not."""
    try:
        from src.settings import get_user_setting_pair, load_settings
        settings = load_settings()
    except Exception:
        return "", ""

    owner_str = owner or ""
    def _pair(prefix: str) -> Tuple[str, str]:
        # `B1479`: the endpoint and its model from one layer, the person's or
        # the install's — never one of each.
        return get_user_setting_pair(f"{prefix}_endpoint_id", f"{prefix}_model",
                                     owner_str, settings)

    ep_id, model = _pair(setting_prefix)

    # Fall back to utility model for task/research/auto-naming if not specifically configured.
    if not ep_id and setting_prefix not in ("utility", "default"):
        ep_id, model = _pair("utility")

    # If the endpoint is STILL not configured, but the caller provided a
    # valid fallback (e.g. the active session model), use that immediately.
    # This prevents background tasks from jumping to the global default_model
    # when the user is mid-conversation with a different model.
    if not ep_id and has_fallback:
        return "", ""

    # Unset Utility (or anything else that didn't have a fallback) means "same as Default Chat Model".
    if not ep_id:
        ep_id, model = _pair("default")

    return (ep_id, model) if ep_id else ("", "")


def configured_model_problem(setting_prefix: str, owner: Optional[str] = None,
                             *, then: str = "Pick a model for this task.") -> str:
    """Why the model the settings name for `setting_prefix` cannot be used
    now, as one sentence — or `""` when nothing is configured, or it can.

    `D-2026-10-07-02` §1: "fails clearly, and states why." `resolve_endpoint`
    answers no model when the configured one is not listed (it is neither used
    nor swapped); a run with no model of its own recorded *"No model yet"* for
    that — false when a default is set and its server is down. This names
    what happened: *"Demo model isn't answering."*, *"gone-70b isn't listed
    by Office LLM now."*, or that the endpoint is gone.
    """
    ep_id, model = _configured_entry(setting_prefix, owner)
    if not ep_id:
        return ""
    from routes.model_routes import unusable_model_sentence

    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(
            ModelEndpoint.id == ep_id, ModelEndpoint.is_enabled == True  # noqa: E712
        )
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        ep = q.first()
        if ep is None:
            return unusable_model_sentence(None, model, then)
        if model and model in _endpoint_hidden_models(ep):
            model = ""
        listed = _endpoint_enabled_models(ep)
        if not listed or (model and model not in listed):
            return unusable_model_sentence(ep, model, then, listed=listed)
        return ""
    finally:
        db.close()


def resolve_endpoint(
    setting_prefix: str,
    fallback_url: Optional[str] = None,
    fallback_model: Optional[str] = None,
    fallback_headers: Optional[Dict] = None,
    owner: Optional[str] = None,
) -> Tuple[Optional[str], Optional[str], Optional[Dict]]:
    """Resolve an endpoint/model from settings, with fallback.

    Args:
        setting_prefix: Settings key prefix, e.g. "research", "task", "utility", "default".
                       Reads ``{prefix}_endpoint_id`` and ``{prefix}_model`` from settings.
        fallback_url:    URL to use if settings are empty or endpoint missing.
        fallback_model:  Model to use if settings are empty.
        fallback_headers: Headers to use if using fallback.

    Returns:
        (endpoint_url, model, headers) — resolved or fallback values.
    """
    ep_id, model = _configured_entry(setting_prefix, owner,
                                     has_fallback=bool(fallback_url and fallback_model))
    if not ep_id:
        return fallback_url, fallback_model, fallback_headers

    db = SessionLocal()
    try:
        ep = db.query(ModelEndpoint).filter(
            ModelEndpoint.id == ep_id,
            ModelEndpoint.is_enabled == True,
        )
        if owner:
            from src.auth_helpers import owner_filter
            ep = owner_filter(ep, ModelEndpoint, owner).first()
        else:
            ep = ep.first()
        if not ep:
            return fallback_url, fallback_model, fallback_headers

        try:
            base, api_key = resolve_endpoint_runtime(ep, owner=owner)
        except Exception as e:
            logger.warning("Could not resolve endpoint runtime credentials: %s", e)
            return fallback_url, fallback_model, fallback_headers
        chat_url = build_chat_url(base)
        headers = build_headers(api_key, base)

        # Discard a configured model the user has since disabled on the
        # endpoint (e.g. a stale `default_model` left pointing at a now-hidden
        # model). Treat it as unset so the picker below selects a live one
        # instead of dispatching to a disabled model that 400s.
        if model and model in _endpoint_hidden_models(ep):
            model = ""
        enabled = _endpoint_enabled_models(ep)
        if not enabled:
            # Nothing listed: ask now (a headless run has no picker to have
            # asked), within the listing's own back-off.
            enabled = ensure_listed(ep)
        # `D-2026-10-07-02` §1. A configured model the endpoint does not list
        # is not used, and is not swapped for another either — that would be
        # the silent default the ruling forbids. This route answers no model,
        # so a candidate chain (`resolve_task_candidates`) goes to its next
        # configured entry and a single caller says it has no model.
        if model and model not in enabled:
            logger.warning(
                "[resolve_endpoint] %s_model %r is not listed by endpoint %s; not used",
                setting_prefix, model, getattr(ep, "id", "?"),
            )
            return chat_url, fallback_model, headers
        # If no (usable) model specified, pick the first enabled chat model.
        if not model:
            model = _first_chat_model(enabled) or ""
        if not model and not fallback_model:
            logger.warning('[resolve_endpoint] no usable model (all models hidden or list empty)')

        return chat_url, model or fallback_model, headers
    except Exception as e:
        logger.debug(f"Could not resolve {setting_prefix} endpoint: {e}")
        return fallback_url, fallback_model, fallback_headers
    finally:
        db.close()


def _resolve_endpoint_by_id_with_descriptor(
    ep_id: str,
    model: Optional[str] = None,
    owner: Optional[str] = None,
    *,
    require_exact_model: bool = False,
) -> Optional[Tuple[Tuple[str, str, Dict], dict]]:
    """Resolve a concrete endpoint/model plus its non-secret descriptor.

    Returns None if the endpoint doesn't exist or is disabled. Used to turn
    a configured fallback entry ({endpoint_id, model}) into a dispatch target.
    """
    if not ep_id:
        return None
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(
            ModelEndpoint.id == ep_id,
            ModelEndpoint.is_enabled == True,
        )
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        ep = q.first()
        if not ep:
            return None
        try:
            base, api_key = resolve_endpoint_runtime(ep, owner=owner)
        except Exception as e:
            logger.warning("Could not resolve endpoint runtime credentials: %s", e)
            return None
        chat_url = build_chat_url(base)
        headers = build_headers(api_key, base)
        m = (model or "").strip()
        enabled_models = _endpoint_enabled_models(ep)
        # `D-2026-10-07-02` §1: an entry naming a model its endpoint does not
        # list is not dispatched to (it was, whenever the list was empty).
        if m and m not in enabled_models and m not in _endpoint_hidden_models(ep):
            return None
        if require_exact_model:
            # Explicit foreground fallback entries are concrete choices. A
            # hidden or known-missing model must disable the entry instead of
            # silently substituting another model from the endpoint.
            if not m or m in _endpoint_hidden_models(ep):
                return None
            if enabled_models and m not in enabled_models:
                return None
        else:
            # Legacy Utility/Vision chains retain their model-repair behavior.
            if m and m in _endpoint_hidden_models(ep):
                m = ""
            if not m:
                m = _first_chat_model(enabled_models) or ""
        if not m:
            return None
        return (
            (chat_url, m, headers),
            {
                "endpoint_id": ep.id,
                "endpoint_label": getattr(ep, "name", None) or ep.id,
                "endpoint_cost_tracked": endpoint_cost_tracked(
                    chat_url,
                    getattr(ep, "endpoint_kind", None),
                ),
                # `B2420`: where the words go, for the provider badge.
                "locality": _locality(chat_url),
            },
        )
    except Exception as e:
        logger.debug(f"Could not resolve endpoint {ep_id}: {e}")
        return None
    finally:
        db.close()


def _locality(url) -> str:
    """`B2420`. ``"local"`` or ``"cloud"`` for a route (`src/route_locality`)."""
    from src.route_locality import locality
    return locality(url)


def resolve_endpoint_by_id(
    ep_id: str,
    model: Optional[str] = None,
    owner: Optional[str] = None,
    *,
    require_exact_model: bool = False,
) -> Optional[Tuple[str, str, Dict]]:
    """Resolve a specific endpoint id (+ optional model) to its runtime route."""

    resolved = _resolve_endpoint_by_id_with_descriptor(
        ep_id,
        model,
        owner=owner,
        require_exact_model=require_exact_model,
    )
    return resolved[0] if resolved else None


def resolve_route_descriptor(
    endpoint_url: str,
    model: str,
    headers: Optional[Dict] = None,
    owner: Optional[str] = None,
) -> dict:
    """Return the visible endpoint identity for an already-resolved route.

    Headers are compared only inside the process so two endpoints using the
    same provider URL/model but different credentials remain distinguishable.
    No credential material is returned or logged.
    """

    if not endpoint_url or not model:
        return {
            "endpoint_id": None,
            "endpoint_label": "Selected route",
            "endpoint_cost_tracked": endpoint_cost_tracked(endpoint_url),
            "locality": _locality(endpoint_url),
        }
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        expected = (endpoint_url.rstrip("/"), model, headers or {})
        for ep in q.all():
            resolved = _resolve_endpoint_by_id_with_descriptor(
                ep.id,
                model,
                owner=owner,
                require_exact_model=True,
            )
            if not resolved:
                continue
            candidate, descriptor = resolved
            actual = (candidate[0].rstrip("/"), candidate[1], candidate[2] or {})
            if actual == expected:
                return descriptor
    except Exception as e:
        logger.debug("Could not identify selected endpoint route: %s", e)
    finally:
        db.close()
    return {
        "endpoint_id": None,
        "endpoint_label": "Selected route",
        "endpoint_cost_tracked": endpoint_cost_tracked(endpoint_url),
        "locality": _locality(endpoint_url),
    }


def resolve_route_descriptor_by_id(
    endpoint_id: str,
    endpoint_url: str,
    model: str,
    headers: Optional[Dict] = None,
    owner: Optional[str] = None,
) -> Optional[dict]:
    """Resolve a selected route's identity without relying on row order.

    The explicit endpoint id is still verified against the resolved runtime
    route. This prevents stale or mismatched request metadata from being used
    for attribution while disambiguating endpoints whose routes are otherwise
    identical.
    """

    resolved = _resolve_endpoint_by_id_with_descriptor(
        endpoint_id,
        model,
        owner=owner,
        require_exact_model=True,
    )
    if not resolved:
        return None
    candidate, descriptor = resolved
    expected = ((endpoint_url or "").rstrip("/"), model, headers or {})
    actual = (candidate[0].rstrip("/"), candidate[1], candidate[2] or {})
    return descriptor if actual == expected else None


def resolve_utility_fallback_candidates(owner: Optional[str] = None) -> list:
    """Configured fallback chain for the Utility model (`utility_model_fallbacks`)."""
    return _resolve_fallback_candidates("utility_model_fallbacks", owner=owner)


def resolve_vision_fallback_candidates(owner: Optional[str] = None) -> list:
    """Configured fallback chain for the Vision model (`vision_model_fallbacks`)."""
    return _resolve_fallback_candidates("vision_model_fallbacks", owner=owner)


def _resolve_fallback_candidates(setting_key: str, owner: Optional[str] = None) -> list:
    try:
        from src.settings import get_user_setting, load_settings
        settings = load_settings()
        chain = get_user_setting(setting_key, owner or "", settings.get(setting_key) or []) or []
    except Exception:
        return []
    return resolve_fallback_entries(chain, owner=owner)


def resolve_fallback_entries(
    entries,
    owner: Optional[str] = None,
    *,
    require_exact_model: bool = False,
) -> list:
    """Resolve ordered endpoint/model entries within the caller's owner scope."""

    out = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        resolved = resolve_endpoint_by_id(
            entry.get("endpoint_id", ""),
            entry.get("model", ""),
            owner=owner,
            require_exact_model=require_exact_model,
        )
        if resolved and resolved not in out:
            out.append(resolved)
    return out


def resolve_fallback_entries_with_descriptors(
    entries,
    owner: Optional[str] = None,
    *,
    require_exact_model: bool = False,
) -> list:
    """Resolve ordered entries while retaining safe endpoint provenance."""

    out = []
    seen = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        resolved = _resolve_endpoint_by_id_with_descriptor(
            entry.get("endpoint_id", ""),
            entry.get("model", ""),
            owner=owner,
            require_exact_model=require_exact_model,
        )
        if not resolved:
            continue
        candidate, descriptor = resolved
        if any(candidate == prior for prior in seen):
            continue
        seen.append(candidate)
        out.append((candidate, descriptor))
    return out
