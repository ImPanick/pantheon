# SPDX-License-Identifier: AGPL-3.0-or-later
# app.py — slim orchestrator
import mimetypes
import os
import sys
import asyncio
import collections
import contextlib
import hashlib
import time
from src.background_tasks import spawn_tracked
from src.utc_clock import utcnow_naive  # `B2196`: not the deprecated datetime.utcnow()

# On Windows, asyncio.create_subprocess_exec/shell require the ProactorEventLoop.
# When started via `python -m uvicorn` from a terminal, uvicorn sets this
# automatically. But the VS Code debugger (and other non-uvicorn entrypoints)
# use the default SelectorEventLoop, which raises NotImplementedError on any
# subprocess call. Force ProactorEventLoop here so the right loop is always
# used, regardless of how the process is launched.
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())


def register_static_mime_types() -> None:
    """Force stable JS module MIME types across platforms.

    Some native Windows setups inherit stale/incorrect registry mappings for
    ``.js``/``.mjs``, which can make Starlette serve ES modules with a non-JS
    ``Content-Type`` and cause the UI to load but fail on click. Re-register the
    standard MIME types at startup so static assets are served consistently.
    """

    mimetypes.add_type("text/javascript", ".js")
    mimetypes.add_type("application/javascript", ".mjs")


register_static_mime_types()

# Windows: force HuggingFace/fastembed to COPY model files instead of symlinking.
# On a network-share/UNC data dir Windows can't follow HF's symlinks ([WinError
# 1463]), so the ONNX embedding model fails to load. huggingface_hub reads this
# at import time, so set it before anything pulls it in. (Mirrored in
# src/embeddings.py for non-server entrypoints.)
if os.name == "nt":
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS", "1")
    os.environ.setdefault("HF_HUB_DISABLE_SYMLINKS_WARNING", "1")

from dotenv import load_dotenv
# encoding="utf-8-sig" tolerates a UTF-8 BOM in .env — a common Windows gotcha
# when the file is saved from Notepad. Without this, the first key parses as
# "﻿APP_BIND" instead of "APP_BIND", so whatever the file sets first is
# silently ignored (issue #142, which met it on `AUTH_ENABLED`).
# utf-8-sig reads plain UTF-8 (no BOM) identically, so this is safe everywhere.
load_dotenv(encoding="utf-8-sig")

import logging
import secrets
from datetime import datetime, timezone
from typing import Dict

from concurrent.futures import ThreadPoolExecutor
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request, HTTPException
from fastapi.responses import JSONResponse, FileResponse
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.middleware.gzip import GZipMiddleware

# Core imports
from core.constants import (
    BASE_DIR, STATIC_DIR,
    REQUEST_TIMEOUT, AUTH_FILE,
)
from core.database import SessionLocal, ApiToken
from core.api_tokens import (
    bearer_credential as _bearer_credential,
    is_expired as _token_expired,
    register_cache_invalidator as _register_token_cache_invalidator,
)
from core.middleware import (
    ANOTHER_ORIGIN,
    SecurityHeadersMiddleware,
    SignInBodyLimit,
    get_application_route_path,
    is_cors_preflight,
    path_is_route_or_child,
    sent_from_another_origin,
    with_asgi_root_path,
)
from core.auth import AuthManager, normalize_known_username
from core.exceptions import (
    SessionNotFoundError, InvalidFileUploadError,
    LLMServiceError, WebSearchError,
)

import bcrypt as _bcrypt

from src.app_helpers import (
    abs_join,
    inline_script_hashes_for_file,
    serve_generated_html,
    serve_html_with_nonce,
)
from src.env_flags import env_flag
from src.generated_images import GENERATED_IMAGE_HEADERS, resolve_generated_image_path
from src.owner_identity import warn_ignored_auth_switches
from src.static_representations import prepared_response
from starlette.responses import RedirectResponse

# ========= LOGGING =========
import logging.handlers
from core.constants import DATA_DIR

_root_logger = logging.getLogger()
_root_logger.setLevel(logging.INFO)
_formatter = logging.Formatter('%(asctime)s - %(name)s - %(levelname)s - %(message)s')

# Clear existing handlers to avoid duplicates
for _h in list(_root_logger.handlers):
    _root_logger.removeHandler(_h)

_console_h = logging.StreamHandler()
_console_h.setFormatter(_formatter)
_root_logger.addHandler(_console_h)

try:
    _log_dir = os.path.join(DATA_DIR, "logs")
    os.makedirs(_log_dir, exist_ok=True)
    _log_file = os.path.join(_log_dir, "app.log")

    # RotatingFileHandler is not multi-process safe (e.g. if uvicorn is run with --workers N).
    # Pantheon is single-process by convention, so this is acceptable, but be aware that
    # concurrent log rotation issues can arise if multiple workers are configured.
    _file_h = logging.handlers.RotatingFileHandler(
        _log_file, maxBytes=5 * 1024 * 1024, backupCount=3, encoding="utf-8"
    )
    _file_h.setFormatter(_formatter)
    _root_logger.addHandler(_file_h)
except Exception as e:
    _root_logger.warning(f"Failed to initialize file logging handler (falling back to console-only): {e}")

logger = logging.getLogger(__name__)

# `B1013`. Before anything builds an httpx client: an IPv6 range in NO_PROXY
# made httpx raise on every client it built (its reader turns `fd00::/8` into a
# pattern its own parser refuses). The entry is kept from httpx, not from the
# environment, and the log says which, here.
from src.paced_http import guard_environment_reader
guard_environment_reader()

# ========= APP =========
# Lifespan is defined below (after all helpers it references are in scope)
# and passed to FastAPI so we can use the modern context-manager lifecycle
# instead of the deprecated @app.on_event("startup"/"shutdown") decorators.
app = FastAPI(
    title="AI Chat Application",
    description="Comprehensive AI chat with memory, research, and multi-modal capabilities",
    version="1.0.0",
    # `B212`. The framework's own `/docs` and `/redoc` handlers are switched
    # off so this file can serve the same documents from this origin instead —
    # see `serve_swagger_ui` below. This is not "docs off": `/docs` is
    # registered again a few hundred lines down, from vendored bytes, and it
    # renders for the first time in this repository's history. `openapi_url` is
    # deliberately NOT disabled — `src/tools/system.py` (`do_app_api`,
    # `action: "endpoints"`) fetches `/openapi.json` over the loopback with the
    # internal-tool header, so the schema is a shipped feature with a caller in
    # the tree and turning it off would break the agent's API discovery.
    docs_url=None,
    redoc_url=None,
)

# ========= THE SIGN-IN DOORS' BODIES =========
# Innermost, so its refusal is raised in the route that was reading. The doors
# are `AUTH_EXEMPT_EXACT`, below: a method on a path, so an admin's save to a
# path whose read is public is an ordinary route.
app.add_middleware(SignInBodyLimit, is_door=lambda method, path: method in AUTH_EXEMPT_EXACT.get(path, ()))

# ========= CORS =========
CORS_ALLOW_METHODS = ["GET", "POST", "PUT", "PATCH", "DELETE"]
allowed_origins = [o.strip() for o in
                   os.getenv("ALLOWED_ORIGINS", "http://localhost,http://127.0.0.1").split(",")]
_allowed_origins = frozenset(allowed_origins)
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=CORS_ALLOW_METHODS,
    allow_headers=[
        "Accept",
        "Authorization",
        "Content-Type",
        "X-API-Key",
        "X-Auth-Token",
        "X-Pantheon-Internal-Token",
        "X-Pantheon-Owner",
        "X-Requested-With",
        "X-TZ-Offset",
    ],
)

# ========= RESPONSE COMPRESSION (gzip) =========
# The frontend's text assets (style.css, index.html, the JS bundles) shipped
# uncompressed on every cold load. gzip cuts CSS/JS/HTML by ~75-85% on the wire
# with no behavioural change. Starlette's GZipMiddleware excludes
# `text/event-stream` by default, so the SSE streams (chat, shell, research,
# model-probe — all served with media_type="text/event-stream") are never
# compressed or buffered; only complete bodies over minimum_size are. The
# security-header middleware composes cleanly on top.
# `B1227`: the `/static` mount's text files no longer reach this compressed
# per request — they arrive compressed once per version of the file
# (`src/static_representations.py`, which mirrors the floor and level here)
# and carry `Content-Encoding`, so this passes them through. It still
# compresses the API's bodies.
app.add_middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)


# ========= ACCESS LOG: `/static/` AT DEBUG (`P23-07`, `PERF-M-16`) =========
# uvicorn logs every request at INFO, and a page load is ~190 of them for the
# shell's modules, fonts and icons — measured by the perf audit, 11,274 access
# lines in a 45-minute session, the requests that said anything lost among them.
# A `/static/` file served is now a DEBUG line (kept, and shown when uvicorn's
# level is debug); a `/static/` request that failed (4xx/5xx) stays at INFO.
# A filter on the logger, not a handler: `uvicorn app:app` configures logging
# before this module is imported and `uvicorn.run(app)` after, and
# `logging.config.dictConfig` replaces a logger's handlers but keeps its filters.
class StaticAccessAtDebug(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args if isinstance(record.args, tuple) else ()
        if len(args) < 5:
            return True
        path, status = args[2], args[4]
        if not (isinstance(path, str) and path.startswith("/static/")):
            return True
        try:
            if int(status) >= 400:
                return True
        except (TypeError, ValueError):
            return True
        if not logging.getLogger("uvicorn.access").isEnabledFor(logging.DEBUG):
            return False
        record.levelno, record.levelname = logging.DEBUG, "DEBUG"
        return True


if not any(isinstance(f, StaticAccessAtDebug) for f in logging.getLogger("uvicorn.access").filters):
    logging.getLogger("uvicorn.access").addFilter(StaticAccessAtDebug())

# ========= REQUEST TIMEOUT (FALLBACK FOR HUNG HANDLERS) =========
# If a single request takes longer than REQUEST_HARD_TIMEOUT, abort it and
# return 504 instead of holding the event loop hostage. Whitelisted paths
# (streaming, long-running shell exec, research) are exempt because they
# legitimately stay open. Without this, a single hung subprocess.run or
# missing-timeout httpx call locks up the entire server for everyone.
import asyncio as _asyncio
from starlette.middleware.base import BaseHTTPMiddleware as _BaseHTTPMiddleware
from starlette.responses import JSONResponse as _JSONResponse

REQUEST_HARD_TIMEOUT = float(os.getenv("REQUEST_HARD_TIMEOUT", "45"))
_TIMEOUT_EXEMPT_PREFIXES = (
    "/api/chat",            # streaming
    "/api/shell/stream",    # SSE
    "/api/research",        # multi-minute jobs
    "/api/model/download",  # tmux setup may run pip installs
    "/api/model/probe",     # SSE; iterates models with up to 8s timeout each
    "/api/model-endpoints", # /probe sub-route also iterates models
    "/api/cookbook/setup",  # remote pacman/apt installs
    "/api/upload",          # large files
    "/api/image",           # diffusion proxies (inpaint/harmonize/upscale/etc.) — own 120s httpx timeout
    "/api/memory/audit",    # retains own 120s LLM inactivity timeout
    # Images of your own (the owner, 2026-12-10): an admin's upload of an
    # operating-system image, gigabytes streamed to disk and on to the VM host;
    # bounded by the client's own transfer timeout (`own_image_add`).
    "/api/workstation/own-images/upload",
)
# `B1496`. Paths with an id in the middle, which a prefix cannot name.
#
# *Test this step* (`POST /api/workflows/{id}/nodes/{node}/test`) runs one step
# — often a model round — and a local model slower than this ceiling could
# never be tested: the 504 said "Request exceeded 45s timeout", which nobody
# can act on (`Law 15`), and `B1093` made it at least honest (the test is
# cancelled with the request). It is exempt now because it is bounded twice
# already: by the test's own budget (`TaskScheduler.test_workflow_node` — the
# workflow's time limit, else five minutes, said as "Timed out after …") and
# by the person waiting (`_while_the_request_waits` cancels it the moment the
# page stops waiting). Anything else under `/api/workflows` keeps the ceiling.
import re as _re_ceiling
_TIMEOUT_EXEMPT_PATTERNS = (
    _re_ceiling.compile(r"^/api/workflows/[^/]+/nodes/[^/]+/test/?$"),
    # `B1961`. *Compact* (`POST /api/session/{id}/compact`) asks the utility
    # model and then the chat's own for the summary, each with the time a
    # local reasoning model needs (`B1731`: 180 s local, 90 s remote), and
    # condenses the chat itself when neither answers, so it is bounded
    # already. Under the ceiling a slow summary was answered "Request exceeded
    # 45s timeout" while the compaction finished behind that answer and
    # rewrote the chat (`B1093`). Matched on the route path (`B1958`).
    _re_ceiling.compile(r"^/api/session/[^/]+/compact/?$"),
)


def _exempt_from_request_ceiling(path: str) -> bool:
    """Is this request path one the request ceiling leaves alone?"""
    return (any(path.startswith(p) for p in _TIMEOUT_EXEMPT_PREFIXES)
            or any(p.match(path) for p in _TIMEOUT_EXEMPT_PATTERNS))


# These three run on every request and on every word of a streamed reply.
# Starlette's `BaseHTTPMiddleware` runs what is inside it in a task of its own
# and hands each piece of the answer across, which was most of what a small
# request cost the server. So the two that only watch are plain ASGI, and the
# ceiling keeps that class for the requests it watches over, whose handler has
# to be let finish after the 504, and stands aside for the ones it does not.
class _RequestTimeoutMiddleware(_BaseHTTPMiddleware):
    async def __call__(self, scope, receive, send):
        # `B1958`. The route path, as `AuthMiddleware` reads it: under
        # `--root-path`, `request.url.path` carries the prefix and no exemption
        # above ever matched.
        if scope["type"] != "http" or _exempt_from_request_ceiling(get_application_route_path(scope) or ""):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)

    async def dispatch(self, request, call_next):
        try:
            return await _asyncio.wait_for(call_next(request), timeout=REQUEST_HARD_TIMEOUT)
        except _asyncio.TimeoutError:
            return _JSONResponse(
                {"detail": f"Request exceeded {REQUEST_HARD_TIMEOUT:.0f}s timeout"},
                status_code=504,
            )


class _InteractiveActivityMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        from src.interactive_gate import should_track_interactive_request, track_interactive_request

        # `B1958`: the route path, so the page's own polls stay passive under
        # `--root-path` instead of each stopping background work.
        method = scope.get("method", "")
        path = (get_application_route_path(scope) or "") if scope["type"] == "http" else ""
        if scope["type"] != "http" or not should_track_interactive_request(path, method):
            await self.app(scope, receive, send)
            return
        async def _stop_background():
            try:
                await task_scheduler.stop_background_tasks_for_foreground(reason=f"foreground request {method} {path}")
            except Exception:
                logging.getLogger("app.foreground_gate").debug("foreground task stop failed", exc_info=True)
        spawn_tracked(_stop_background())
        # Counted until its answer starts: a reply that streams is counted by
        # its run (`_has_active_chat_stream`), not by whoever is reading it.
        async with contextlib.AsyncExitStack() as counted:
            await counted.enter_async_context(track_interactive_request(path, method))

            async def _send(message):
                if message["type"] == "http.response.start":
                    await counted.aclose()
                await send(message)
            await self.app(scope, receive, _send)


class _SlowRequestLogMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start, answered = time.perf_counter(), False

        def _answered(status):
            nonlocal answered
            if answered:
                return
            answered = True
            elapsed = time.perf_counter() - start
            try:
                threshold = float(os.getenv("PANTHEON_SLOW_REQUEST_LOG_SECONDS", "0.75") or "0.75")
            except Exception:
                threshold = 0.75
            if elapsed >= threshold:
                logging.getLogger("app.slow_request").warning(
                    "slow_request method=%s path=%s status=%s elapsed=%.3fs",
                    scope["method"],
                    scope["path"],
                    status,
                    elapsed,
                )

        async def _send(message):
            if message["type"] == "http.response.start":
                _answered(message["status"])
            await send(message)
        try:
            await self.app(scope, receive, _send)
        finally:
            _answered(500)


app.add_middleware(_RequestTimeoutMiddleware)
app.add_middleware(_InteractiveActivityMiddleware)
app.add_middleware(_SlowRequestLogMiddleware)

# ========= AUTH =========
from routes.auth_routes import setup_auth_routes, SESSION_COOKIE
from src.roles import install_role_layer

auth_manager = AuthManager()
app.state.auth_manager = auth_manager
# `P23-07` (`PERF-M-15`): the one the policy checks ask for (`core.auth.shared_auth_manager`).
from core.auth import register_shared_auth_manager
register_shared_auth_manager(auth_manager)
# `B2551`: rows filed under a name that is an account are given its id.
from src.owner_ids import backfill_at_start as _owner_ids_backfill
_owner_ids_backfill(auth_manager)
# `B2554`: design and note shares and board members move onto grants, once;
# the old rows are kept in data/retired first (`python -m src.access --restore`).
from src.access import move_old_shares_at_start as _move_old_shares
_move_old_shares(auth_manager)
# `P11-02`. The one line `P12-01` left this registry waiting for: from here on
# `settings.resolve_limit` consults the caller's role profile before the
# instance setting, the environment and the built-in default — for every byte
# cap, every upload throttle and every auth throttle at once, with no call site
# changing. With no roles defined the provider answers `None` for every key and
# the layers below decide exactly as they did (`Law 1`).
install_role_layer(auth_manager)
# `D-2026-10-07-02` §2 — the owner, verbatim: *"there is always authentication.
# What's toggleable is registration. We keep it this way."* So `AuthMiddleware`
# below is installed unconditionally. Until 2026-10-07 it existed only when
# `AUTH_ENABLED` was on, and `LOCALHOST_BYPASS=true` waved a direct loopback
# request past it; an operator who still sets either is told once, here, that
# it changed nothing (`src/owner_identity.py`, which says why the answer is to
# ignore and log rather than to refuse to start). What answers before a sign-in
# is exactly what `_is_auth_exempt` names, the internal-tool loopback, and a
# CORS preflight; a bearer token is a sign-in of its own.
warn_ignored_auth_switches(logger)

# `B542`. **An exemption is a method on a path, not a path.** Each entry names
# the methods that answer before a sign-in, and every other method on the same
# path meets the middleware like any route. Until 2026-10-26 this was a set of
# paths, so `/api/auth/features` and `/api/auth/settings` — listed for the
# pre-login page's *reads* (feature flags, keybinds) — exempted the POSTs that
# rewrite the feature toggles and every app setting, credentials included, and
# only each handler's own admin check stood in front of an unauthenticated
# write. The adversary (`Law 17`): anyone who can reach the port, the day a
# refactor of either handler drops that check. The only writes left here are
# the sign-in doors themselves, which must answer to a person who has no
# session yet; `tests/test_an_exemption_answers_only_the_methods_it_names.py`
# walks the real routing table and fails on any other.
AUTH_EXEMPT_EXACT = {
    "/api/auth/setup": {"POST"},
    "/api/auth/signup": {"POST"},
    "/api/auth/login": {"POST"},
    "/api/auth/logout": {"POST"},
    # `B2456`: single sign-on's doors. Each answers 404 until an admin turns
    # its kind on; the ACS is the one write, the SAML IdP's answer.
    "/api/auth/sso/oidc/start": {"GET", "HEAD"},
    "/api/auth/sso/oidc/callback": {"GET", "HEAD"},
    "/api/auth/sso/saml/start": {"GET", "HEAD"},
    "/api/auth/sso/saml/acs": {"POST"},
    "/api/auth/sso/saml/metadata": {"GET", "HEAD"},
    "/api/auth/status": {"GET", "HEAD"},
    "/api/auth/features": {"GET", "HEAD"},
    "/api/auth/settings": {"GET", "HEAD"},
    "/api/auth/integrations/presets": {"GET", "HEAD"},
    "/api/health": {"GET", "HEAD"},
    # `B441`. The readiness probe an orchestrator asks, which cannot sign in.
    # A caller with no session is told `ready` and nothing else (the handler).
    "/api/ready": {"GET", "HEAD"},
    "/api/version": {"GET", "HEAD"},
    "/login": {"GET", "HEAD"},
}
# **What `/static` hands a caller with no session, written down (`B370`).**
# Assets: the stylesheet, the modules, the fonts, the icons, the manifest —
# the login page loads them before anyone is signed in, so the prefix has
# to be exempt (`B262`). **No document.** Every HTML document under the
# mount is a page a route serves, listed in `ROUTE_OWNED_STATIC_PAGES`
# below, and the mount answers a request for one with a 302 to that route,
# which stands behind this middleware like any page. So the only documents
# an anonymous caller is handed are the routes named in `AUTH_EXEMPT_EXACT`
# above — `/login`, which is the point. Measured 2026-10-02 before this:
# three developer sandboxes under the mount (`wave-variants.html`,
# `whirlpool-variants.html`, `modal-control-variants.html`) answered 200
# with no cookie while `/`, `/docs` and `/backgrounds` answered
# `302 → /login`. `.pantheon/check-auth-map.py` rule F fails the build if a
# document lands under `static/` without a route.
AUTH_EXEMPT_PREFIXES = ["/static"]
# Dynamic paths whose own handler proves identity via a path-embedded
# secret instead of the session/bearer auth. The route handler at
# routes/task_routes.py validates the per-task `webhook_token` itself
# and returns 404 on mismatch, so the path is the credential — the
# UI labels these URLs "no auth needed" precisely because external
# callers (Zapier, n8n, curl) can't supply a session cookie. Without
# this exemption AuthMiddleware rejects every POST with 401 before
# the token is ever checked.
import re as _re
AUTH_EXEMPT_PATTERNS = [
    _re.compile(r"^/api/tasks/[^/]+/webhook/[^/]+/?$"),
    # `B2663`: a set-up host's timer fetches the SSH revocation list; the path
    # is the credential, checked by the handler, and the route is a read.
    _re.compile(r"^/api/hosts/ssh/krl/[^/]+/?$"),
]

def _is_auth_exempt(path: str, method: str) -> bool:
    """Whether `method` on `path` answers before a sign-in (`B542`: both, not
    the path alone). The prefix and the pattern arms are path-only on purpose:
    the `/static` mount answers only reads whatever is asked, and the webhook
    path carries its own credential for whichever method its route takes."""
    methods = AUTH_EXEMPT_EXACT.get(path)
    if methods is not None:
        return str(method or "").upper() in methods
    if any(path_is_route_or_child(path, p) for p in AUTH_EXEMPT_PREFIXES):
        return True
    return any(p.match(path) for p in AUTH_EXEMPT_PATTERNS)

# In-memory token cache: prefix → list[(token_id, token_hash, owner, scopes, expires_at)]. The DB
# query was running on every API-bearer request and scanning bcrypt
# checks linearly. With this cache, we hit the DB only when the cache
# version bumps (token created/revoked) — see _token_cache_invalidate
# in app.state, called by routes/api_token_routes.
_token_cache: dict = {}
_token_cache_lock = _asyncio.Lock()
# Invalidation is a version number, not a flag. The flag this replaces was
# written into `app.state.__dict__`, which shadows Starlette's `State` storage,
# so the `= False` a refresh wrote never reached it: after the first
# invalidation every bearer request rebuilt the whole map under one lock. A
# flag reset by the refresh would also lose a revocation that lands during the
# refresh's read; a version the refresh snapshots before reading cannot.
_token_cache_version = 1
_token_cache_built_version = 0


# `B2756`. With more than one copy of Pantheon the map is one per copy, and a
# token made or revoked on one was not made or revoked on the others: found by
# booting two copies, where a revoked token went on answering on the copy that
# had not heard. The copy that changes one says so on the line between them
# (`src/bus.py`), and because that line can be off or down, a map on a shared
# database is also read again after this many seconds.
_TOKEN_CACHE_SHARED_MAX_AGE_S = 15.0
_TOKENS_TOPIC = "tokens"
_token_cache_built_at = 0.0


def _token_cache_changed_elsewhere(_body=None, _origin: str = "") -> None:
    global _token_cache_version
    _token_cache_version += 1


def _token_cache_invalidate():
    _token_cache_changed_elsewhere()
    from src import bus
    bus.publish(_TOKENS_TOPIC, {"changed": True})


def _token_cache_stale() -> bool:
    if _token_cache_built_version != _token_cache_version:
        return True
    from src import leader
    return (not leader.alone()
            and time.monotonic() - _token_cache_built_at > _TOKEN_CACHE_SHARED_MAX_AGE_S)


def _listen_for_token_changes() -> None:
    from src import bus
    bus.on(_TOKENS_TOPIC, _token_cache_changed_elsewhere)


_listen_for_token_changes()
app.state.invalidate_token_cache = _token_cache_invalidate
# Same setter, reachable without a `Request`. Routes keep using
# `app.state.invalidate_token_cache` exactly as before; the agent's tool
# layer runs inside the model loop and has no request to reach through, so
# before this line its `manage_tokens delete` left the revoked token
# authenticating out of the cache until the next restart (`B43`).
_register_token_cache_invalidator(_token_cache_invalidate)
app.state._token_cache = _token_cache

# A bearer token that has already passed bcrypt once, keyed by the SHA-256 of
# the raw token, holding only the token row's id. API tokens are 256-bit random
# strings, so a fast digest is a sufficient key for "this exact token was
# verified"; bcrypt stays the stored hash. A hit is honoured only while that id
# is still among the active candidates for the prefix, so a revoked token
# (the cache refresh drops its row) stops matching on the next request.
_VERIFIED_BEARER_MAX = 1024
_verified_bearer: "collections.OrderedDict[bytes, str]" = collections.OrderedDict()


def _match_bearer_token(raw_token: str, candidates):
    """The candidate row a previously verified `raw_token` belongs to, or None."""
    digest = hashlib.sha256(raw_token.encode()).digest()
    tid = _verified_bearer.get(digest)
    if tid is None:
        return None
    for row in candidates:
        if row[0] == tid:
            _verified_bearer.move_to_end(digest)
            return row
    _verified_bearer.pop(digest, None)
    return None


def _bcrypt_match_bearer_token(raw_token: str, candidates):
    """Check `raw_token` against each candidate's bcrypt hash (off the loop)."""
    encoded = raw_token.encode()
    for row in candidates:
        if _bcrypt.checkpw(encoded, row[1].encode()):
            digest = hashlib.sha256(encoded).digest()
            _verified_bearer[digest] = row[0]
            _verified_bearer.move_to_end(digest)
            while len(_verified_bearer) > _VERIFIED_BEARER_MAX:
                _verified_bearer.popitem(last=False)
            return row
    return None

def _refresh_token_cache():
    """Rebuild the prefix→[(id,hash)] map from the DB."""
    global _token_cache_built_version, _token_cache_built_at
    from collections import defaultdict
    building, started = _token_cache_version, time.monotonic()
    new_map = defaultdict(list)
    db = SessionLocal()
    try:
        rows = db.query(ApiToken).filter(ApiToken.is_active == True).all()
        for r in rows:
            owner_key = normalize_known_username(auth_manager.users, getattr(r, "owner", None))
            if not owner_key:
                logger.warning(
                    "Ignoring active API token '%s' for unknown auth user '%s'",
                    getattr(r, "id", ""),
                    getattr(r, "owner", None),
                )
                continue
            scopes = [s.strip() for s in (getattr(r, "scopes", "") or "chat").split(",") if s.strip()]
            new_map[r.token_prefix].append((r.id, r.token_hash, owner_key, scopes,
                                            getattr(r, "expires_at", None)))
    finally:
        db.close()
    # Swap without an empty moment: the refresh runs in a thread while the
    # loop keeps answering, and a `clear()` first would refuse a valid token.
    _token_cache.update(new_map)
    for stale_prefix in [k for k in _token_cache if k not in new_map]:
        _token_cache.pop(stale_prefix, None)
    _token_cache_built_version = building
    _token_cache_built_at = started

# Headers that prove a request was forwarded by a proxy/tunnel (cloudflared,
# nginx, Caddy, Tailscale Funnel, …). cloudflared connects to the app FROM
# 127.0.0.1, so without this check every tunneled request would look like
# loopback and could bypass auth.
_PROXY_FWD_HEADERS = (
    "cf-connecting-ip", "cf-ray", "cf-visitor",
    "x-forwarded-for", "x-forwarded-host", "x-real-ip", "forwarded",
)

def _is_trusted_loopback(request: Request) -> bool:
    """True ONLY for a DIRECT loopback connection with no proxy/tunnel
    forwarding headers. A bare ``client.host in ('127.0.0.1','::1')`` check is
    unsafe behind a Cloudflare tunnel / reverse proxy: those connect from
    loopback, so a remote visitor would otherwise inherit local trust and
    spoof the internal-tool path. Pantheon's own
    in-process agent loopback calls carry none of these headers, so they still
    qualify."""
    host = request.client.host if request.client else None
    if host not in ("127.0.0.1", "::1"):
        return False
    for _h in _PROXY_FWD_HEADERS:
        if request.headers.get(_h):
            return False
    return True

class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = get_application_route_path(request.scope)
        # A genuine CORS preflight (OPTIONS + Access-Control-Request-Method)
        # carries no credentials by design and must reach CORSMiddleware to be
        # answered. AuthMiddleware runs before CORSMiddleware, so gating the
        # preflight on auth 401s it before CORS can respond -- which blocks
        # every cross-origin browser/WebView client before the real request
        # is sent. Let real preflights through (only OPTIONS w/ the ACRM
        # header; never a credentialed request).
        if is_cors_preflight(request.method, request.headers):
            return await call_next(request)
        if _is_auth_exempt(path, request.method):
            return await call_next(request)
        # In-process internal-tool token bypass. Used by the agent
        # tool layer when it HTTP-loopbacks to admin-gated routes
        # (no admin cookie available in that context). Restricted to
        # loopback clients + matching token to keep it locked down.
        try:
            from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN as _ITT, INTERNAL_TOOL_USER
            _hdr = request.headers.get(INTERNAL_TOOL_HEADER)
            if _hdr and secrets.compare_digest(_hdr, _ITT) and _is_trusted_loopback(request):
                # Impersonation: when the agent's loopback call sets
                # X-Pantheon-Owner, attribute the request to that user only
                # if they exist. Authorization checks remain separate; this
                # is just owner attribution for notes/calendar/etc.
                _impersonate = (request.headers.get("X-Pantheon-Owner") or "").strip()
                _auth_mgr = getattr(request.app.state, "auth_manager", None) or auth_manager
                if _impersonate and _impersonate in getattr(_auth_mgr, "users", {}):
                    request.state.current_user = _impersonate
                else:
                    request.state.current_user = INTERNAL_TOOL_USER
                request.state.api_token = False
                return await call_next(request)
        except Exception as _e:
            logger.warning("Internal tool auth header check failed", exc_info=_e)
        # A direct loopback request is not a sign-in. `LOCALHOST_BYPASS=true`
        # let one through here until 2026-10-07 (`D-2026-10-07-02` §2); the
        # variable is ignored now, and said so at start.
        if not auth_manager.is_configured:
            # No users yet — the sign-in page asks for the admin account
            # (`/api/auth/setup`, exempt above). Nothing else answers.
            if not path.startswith("/api/"):
                return RedirectResponse(
                    url=with_asgi_root_path(request.scope, "/login"),
                    status_code=302,
                )
            return JSONResponse(status_code=401, content={"error": "Setup required"})

        # --- Bearer token auth (API tokens for external integrations) ---
        auth_header = request.headers.get("authorization", "")
        # `bearer_credential` knows every prefix this build accepts, which
        # is one today and two the moment `P0-31`'s rename lands: tokens
        # already pasted into a scrape config or a paired phone were minted
        # under the old prefix and have to keep working. It also matches the
        # scheme case-insensitively, as RFC 7235 requires — that widens what
        # is *offered* to the bcrypt check below and nothing else.
        raw_token = _bearer_credential(auth_header)
        if raw_token is not None:
            # Sanity check: tokens are a 4-char prefix + 43 chars of base64
            if len(raw_token) < 12 or len(raw_token) > 100:
                return JSONResponse(status_code=401, content={"error": "Invalid API token"})
            prefix = raw_token[:8]
            try:
                if _token_cache_stale():
                    async with _token_cache_lock:
                        if _token_cache_stale():
                            await _asyncio.to_thread(_refresh_token_cache)
                candidates = list(_token_cache.get(prefix, ()))
                matched_id = None
                matched_owner = None
                matched_scopes = []
                hit = _match_bearer_token(raw_token, candidates)
                if hit is None and candidates:
                    # bcrypt at the default cost is ~0.3 s of CPU. Run on the
                    # event loop it stalled every other request on the server
                    # for that long, once per bearer-authenticated call.
                    hit = await _asyncio.to_thread(_bcrypt_match_bearer_token, raw_token, candidates)
                if hit is not None:
                    matched_id, _thash, matched_owner, matched_scopes, *_ends = hit
                    matched_scopes = matched_scopes or []
                    # `B2741`. Asked of the clock on every request, since the
                    # map it came from may be older than its end date. Said
                    # plainly: whoever holds the token already knows it is one.
                    if _ends and _token_expired(_ends[0]):
                        return JSONResponse(status_code=401, content={
                            "error": "This API token has expired. An admin can extend it or "
                                     "make a new one in Settings, Integrations."})
                if matched_id:
                    # Update last_used_at off the hot path. Doing it
                    # inline used to keep the request open across an
                    # extra commit; do it fire-and-forget instead.
                    async def _touch_last_used(tid: str):
                        def _do():
                            _db = SessionLocal()
                            try:
                                _db.query(ApiToken).filter(ApiToken.id == tid).update(
                                    {"last_used_at": utcnow_naive()}
                                )
                                _db.commit()
                            finally:
                                _db.close()
                        try:
                            await _asyncio.to_thread(_do)
                        except Exception as _e:
                            logger.debug("Failed to update token last_used_at", exc_info=_e)
                    spawn_tracked(_touch_last_used(matched_id))
                    # Keep bearer-token callers out of normal cookie/user
                    request.state.current_user = "api"
                    request.state.api_token = True
                    request.state.api_token_id = matched_id
                    request.state.api_token_owner = matched_owner
                    request.state.api_token_scopes = matched_scopes
                    return await call_next(request)
            except Exception:
                logger.warning("API token auth error", exc_info=False)
            # Invalid bearer token — reject immediately
            return JSONResponse(status_code=401, content={"error": "Invalid API token"})

        # --- Cookie-based session auth ---
        token = request.cookies.get(SESSION_COOKIE)
        if not auth_manager.validate_token(token):
            if path.startswith("/api/"):
                return JSONResponse(status_code=401, content={"error": "Not authenticated"})
            return RedirectResponse(
                url=with_asgi_root_path(request.scope, "/login"),
                status_code=302,
            )

        # The cookie says who; it does not say which page. A change sent from
        # another origin with it goes no further.
        if sent_from_another_origin(request.method, request.headers, _allowed_origins):
            return JSONResponse(status_code=403, content={"detail": ANOTHER_ORIGIN})

        # Attach current username to request state for downstream routes
        request.state.current_user = auth_manager.get_username_for_token(token)
        request.state.api_token = False
        response = await call_next(request)
        # `B2464`: a person signed in before there was more than one copy, or
        # whose cookie was lost, gets the routing cookie on their next request
        # (`src/route_cookie.py`). Nothing on SQLite.
        try:
            from src.route_cookie import set_on, wanted_for
            _route = wanted_for(request.state.current_user, request)
            if _route:
                from routes.auth_routes import _secure_cookie
                set_on(response, _route, secure=_secure_cookie(request))
        except Exception as _e:
            logger.warning("Could not set the routing cookie", exc_info=_e)
        return response

# `B2745`: inside the sign-in check, so it knows who is asking. A change behind
# an admin gate leaves a row in the admin audit (`src/audit_middleware.py`).
from src.audit_middleware import AdminAuditMiddleware
app.add_middleware(AdminAuditMiddleware)
app.add_middleware(AuthMiddleware)
# `B2463`: outside the sign-in check. With more than one copy, a request about tasks is
# passed to the copy that runs them (`src/leader_forward.py`), which checks
# who is asking itself. A no-op on SQLite.
from src.leader_forward import ForwardToTheLeader
app.add_middleware(ForwardToTheLeader)

# ========= SECURITY HEADERS MIDDLEWARE =========
# Outside everything above, so the answers those give themselves (nobody is
# signed in, a change from another origin, no copy is running tasks) carry the
# same headers as a page's.
app.add_middleware(SecurityHeadersMiddleware)
logger.info("Auth middleware enabled")

# ========= STATIC FILES =========
os.makedirs(STATIC_DIR, exist_ok=True)


# `B262`. Every document under `static/` that a **route** serves, and the route
# that serves it. Three handlers below read their template path out of this
# table and `_RevalidatingStatic` reads the same table, so "which pages does a
# route own?" is answered in one place instead of four (`Law 13`). A page added
# to a route without an entry here is a page the route cannot find, which is
# the direction the drift has to fail in.
#
# **Why the mount has to know.** `AUTH_EXEMPT_PREFIXES` contains `/static` and
# has to: the login page's stylesheet, its modules and its fonts all load from
# there before anyone is logged in. `static/index.html` simply lived inside that
# exemption, so with `AUTH_ENABLED=true` measured 2026-09-16 against the real
# app: `GET /` was `302 → /login` and `GET /static/index.html` was **200 with
# all 292,260 bytes** of the app shell; `/static/login.html` was 200 as well.
# Not a data bypass — every call the shell makes is a separate request
# `AuthMiddleware` still gates — but the whole frontend, every panel and every
# endpoint path its modules fetch, handed to an unauthenticated port.
ROUTE_OWNED_STATIC_PAGES = {
    "index.html": "/",
    "login.html": "/login",
    # Not shipped in this build and never has been (`B140`, `B210`). The entry
    # is here so that if a deployment drops the sandbox page in, the one URL
    # that serves it is still the route — not the mount, and not both.
    "backgrounds.html": "/backgrounds",
    # `B370`. The developer sandboxes. Until 2026-10-02 the mount served them
    # itself — to a caller with no session, under `AUTH_ENABLED=true`, while
    # every page with a route answered `302 → /login`. Each is a
    # self-contained page with its own copy of the styling: no user data, no
    # API path, nothing the app links to. What they published to an
    # unauthenticated port was that this project has loader, whirlpool and
    # modal-control prototypes, documents anyone could fingerprint a
    # deployment with. The row that found this named two; measured 2026-10-02
    # there were three, and nothing would have caught a fourth — rule F of
    # `.pantheon/check-auth-map.py` now does. They are kept (`Law 1`): a
    # developer opens `/static/wave-variants.html` by hand exactly as the
    # page's own text says, the mount sends them here, and the route serves
    # the same bytes to anyone signed in — the bar every other page has.
    # Signed in, not admin: nothing in them is the operator's.
    # `B1474`. The frame a person's Python block runs in. Signed in like any
    # page; the middleware serves it as an opaque-origin sandbox.
    "python-sandbox.html": "/python-sandbox",
    "wave-variants.html": "/sandbox/wave-variants",
    "whirlpool-variants.html": "/sandbox/whirlpool-variants",
    "modal-control-variants.html": "/sandbox/modal-control-variants",
}

# The sandboxes, by the prefix their routes share (`B370`). Derived from the
# table rather than spliced into it, so every reader of the table — this
# module, `.pantheon/check-auth-map.py` rule F, the `P0-17` source-offer test —
# reads one literal dict and none of them has to follow a `**` (`Law 13`).
SANDBOX_ROUTE_PREFIX = "/sandbox/"
DEVELOPER_SANDBOX_PAGES = {
    name: route for name, route in ROUTE_OWNED_STATIC_PAGES.items()
    if route.startswith(SANDBOX_ROUTE_PREFIX)
}


def route_owned_page(filename: str) -> str:
    """Absolute path of a `static/` document a route serves (`B262`)."""
    return abs_join(STATIC_DIR, filename)


def win32_folded_spelling(path: str) -> str:
    """`B1142`. The name Win32 path normalisation would open for `path`,
    casefolded — so the `B262` table can be asked about a spelling the one
    shipped platform where it matters folds and `os.path.normpath` does not.

    Win32 drops trailing dots and spaces from a name (`index.html.`,
    `index.html%20`) and reads `name:stream` as a stream of `name`
    (`index.html::$DATA` is the file's own bytes). Every segment is folded,
    which is a superset of what Win32 does to the middle of a path: wider is
    the safe direction for a rule whose only effect is a redirect to the
    page's own route. An 8.3 short name (`INDEX~1.HTM`) cannot be folded from
    its spelling at all; `_RevalidatingStatic.file_response` catches that one
    by what it resolves to.
    """
    parts = []
    for part in path.replace("\\", "/").split("/"):
        parts.append(part.split(":", 1)[0].rstrip(". "))
    return "/".join(parts).casefold()


class _RevalidatingStatic(StaticFiles):
    """Serve static assets normally, but force the browser to REVALIDATE
    source files (.js/.css/.html) on every load instead of serving a stale
    copy from disk cache. The app ships raw ES modules with no build step or
    versioned URLs, so browsers were caching modules across deploys — a code
    change wouldn't appear without a manual hard-refresh. `no-cache` keeps the
    cached bytes but requires a conditional request; unchanged files still
    return a cheap 304 (ETag/Last-Modified are preserved).

    `B211`: it also authorises the inline scripts of the HTML documents it
    serves. `serve_html_with_nonce` gives `/` and `/login` a `'sha256-…'`
    source per inline block (`B141`); the documents under this mount went out
    with nothing, because a mount has no route handler to stamp
    `request.state` from. A `script-src` naming any nonce or hash source
    refuses every inline block it does not name, so
    `static/wave-variants.html` and `static/whirlpool-variants.html` — which
    are *entirely* one inline block each — have been served 200 and rendered
    an empty frame since before the fork.

    **The fix is at the mount and not at the two pages** (`Law 13`). Fixing the
    two that are broken today leaves the third `*-variants.html` prototype and
    the next page anyone adds to be found by whoever opens it. Every `.html`
    this mount serves gets the sources for its own inline blocks, derived from
    the bytes on disk and written down nowhere.

    *Since `B370` (2026-10-02) the mount serves none of those pages itself:
    the three prototypes are in `ROUTE_OWNED_STATIC_PAGES`, and their routes
    authorise the same blocks through `serve_html_with_nonce`, from the same
    `_read_page` cache. This stays (`Law 1`) — it costs nothing, and it is what
    a document dropped under `static/` by hand renders with until rule F of
    `.pantheon/check-auth-map.py` sends its author to give it a route.*

    **This is not a widening and it cannot become one.** A hash authorises
    exactly the bytes it was computed over, and `STATIC_DIR` is the shipped
    bundle: no route in this tree writes into it (`grep STATIC_DIR` is
    `src/constants.py`, `theme_advanced_keys.py`, the `makedirs` above and this
    mount), so nothing user-supplied can arrive here and be hashed. If that
    ever changes, this is the line that has to change with it.
    """

    async def get_response(self, path, scope):
        """Send a client asking for a route-owned document to that route.

        **`B262`.** `index.html` and `login.html` are templates the app renders
        through `serve_html_with_nonce`; a raw second copy of them reachable at
        `/static/…` is the defect, and the auth bypass is only its first
        consequence. The second is `B120`: `sw.js` narrowed its navigation
        handler precisely so a `/static/*.html` navigation is never answered
        with the app shell, and the shell was sitting at a `/static/*.html`
        URL — so "Add to Home Screen" from there installed a PWA whose launch
        URL the worker holds no document for.

        **A redirect and not a 404** (`Law 1`). The file is on disk and a 404
        would be a lie about that; nothing is taken away, the bytes are still
        reachable from this URL, they just arrive from the route that owns
        them and therefore through the gate that route is behind. That is also
        what keeps the fix from touching the rest of the mount: the table's
        filenames are redirected and every other byte under `/static` — the
        stylesheet, the modules, the fonts, the icons — is served exactly as
        before, unauthenticated, because the login page needs all of it
        *while logged out*.

        **`B370` put the developer sandboxes in the table** — they were the
        last documents this mount handed to a caller with no session. `B120`
        and `B122` both require a deep-linked `/static/*-variants.html`
        navigation to reach the network rather than the cached shell, and it
        still does: the network answers with this redirect, and the route
        answers with the page.

        **302 and not 301**: a permanent redirect is cached by browsers until
        they are cleared, so it would outlive the decision. This one is
        reversible by redeploying.

        `path` is what `StaticFiles.get_path` produced — `os.path.normpath` of
        the URL's remainder — so `/static/./index.html`, `/static//index.html`
        and `/static/index.html/` all arrive here as `index.html`. Matched
        casefolded because a case-insensitive filesystem (macOS, Windows)
        serves `INDEX.HTML` out of `index.html`, and a rule that guards an
        auth boundary may not be the one thing on the path that is
        case-sensitive.

        **`B1142`: a spelling is a lead, not the decision.** Windows resolves
        more spellings to `index.html` than `normpath` and `casefold` fold —
        `index.html.`, `index.html%20`, `index.html::$DATA`, the 8.3 name
        `INDEX~1.HTM` — and each would have missed this table and been served
        by `StaticFiles.lookup_path`. So this asks twice: here, by the spelling
        Win32 would open (`win32_folded_spelling`), which also covers a page a
        deployment names but did not ship; and in `file_response`, by **the
        file the path resolved to** (`os.path.samestat` against each table
        entry), which no spelling can get round — an 8.3 name, a hard link, a
        symlink, a case-insensitive volume all arrive there as the same file.
        """
        owner = ROUTE_OWNED_STATIC_PAGES.get(win32_folded_spelling(path.replace(os.sep, "/")))
        # Only what a mount answers at all. `StaticFiles.get_response` refuses
        # anything but GET and HEAD with a 405, and redirecting a POST instead
        # would be this rule quietly widening the methods the mount accepts.
        if owner is not None and scope.get("method") in ("GET", "HEAD"):
            return RedirectResponse(
                url=with_asgi_root_path(scope, owner), status_code=302,
            )
        resp = await super().get_response(path, scope)
        # `B1227`: a text file's answer is prepared once per version of the
        # file and kept — compressed once, a stylesheet's comments emptied
        # where that cannot change what the browser does — instead of
        # `GZipMiddleware` compressing the same bytes on every miss
        # (`src/static_representations.py`). A `304`, a redirect and anything
        # not text pass through as they were.
        resp = await prepared_response(resp, scope)
        if path.endswith((".js", ".css", ".html")):
            resp.headers["Cache-Control"] = "no-cache"
        if path.replace(os.sep, "/") == "sw.js":
            # `P23-07` (`PERF-M-1`). A worker's scope may not reach above its
            # script's folder unless the script's response says so, and this
            # one lives in `/static/` — so it was registered at `/static/` and
            # controlled no page the app serves: 0 of 188 responses came from
            # it, and an offline reload was a browser error page. On the `304`
            # too: a browser refreshing the worker reads the merged headers.
            resp.headers["Service-Worker-Allowed"] = "/"
        return resp

    def file_response(self, full_path, stat_result, scope, status_code=200):
        """Stamp the page's inline-script sources, then serve it as usual.

        **This override is here and not in `get_response`, and the reason is
        the `304`.** `StaticFiles.file_response` is the one place both answers
        come from: it builds the `FileResponse`, and when the client's copy is
        still good it throws that away and returns a `NotModifiedResponse`
        carrying only headers — no body and no `.path` to hash. A hook further
        out sees a 304 it cannot identify a file from, and a `304` that goes
        out under a policy naming no hashes is the RFC 9111 §4.3.4 hazard
        `B121` measured: the client updates its stored headers from the `304`
        and is left holding the stored HTML under a policy that authorises
        none of it. Hashing here means both answers carry the same sources
        because both are functions of the same file.

        A read failure leaves the response exactly as it was — no sources,
        every inline block refused, which is where this started. It may not
        turn a served file into a 500.

        `B1142`. And before anything: the file about to be served is compared
        with every route-owned page by what it **is** — `os.path.samestat` —
        and a match goes to that page's route, whatever the URL spelled. This
        is the one place every served byte passes, the `304` included, so it
        is where the `B262` rule cannot be spelled round.
        """
        owner = self._route_owning(stat_result)
        if owner is not None and scope.get("method") in ("GET", "HEAD"):
            return RedirectResponse(url=with_asgi_root_path(scope, owner), status_code=302)
        page = os.fspath(full_path)
        if page.endswith(".html"):
            try:
                hashes = inline_script_hashes_for_file(page)
            except Exception:
                logger.exception("Failed to hash inline scripts in %s", page)
            else:
                if hashes:
                    # `SecurityHeadersMiddleware` reads this off its own
                    # `Request` after `call_next`; both are views on the same
                    # `scope["state"]` dict, which is the channel
                    # `serve_html_with_nonce` uses from a route handler.
                    scope.setdefault("state", {})["csp_script_hashes"] = hashes
        return super().file_response(full_path, stat_result, scope, status_code)

    def _route_owning(self, stat_result):
        """`B1142`. The route of the table entry `stat_result` is the same file
        as, in this mount's own directories, or `None`. An entry not on disk
        (`backgrounds.html` is not shipped) matches nothing here; the spelling
        check in `get_response` still sends its name to its route."""
        if stat_result is None:
            return None
        for directory in self.all_directories:
            for name, route in ROUTE_OWNED_STATIC_PAGES.items():
                try:
                    owned = os.stat(os.path.join(directory, name))
                except OSError:
                    continue
                if os.path.samestat(owned, stat_result):
                    return route
        return None


app.mount("/static", _RevalidatingStatic(directory=STATIC_DIR), name="static")

# ========= GENERATED IMAGES =========
@app.get("/api/generated-image/{filename}")
# `B1609`: a plain `def` — it awaits nothing, so its session (and any IMAP) work runs in the thread pool.
def serve_generated_image(filename: str, request: Request):
    """Serve generated images from the data directory."""
    img_path = resolve_generated_image_path(filename)
    # SECURITY: filename is the only key, so anyone who knows / guesses a
    # 12-hex content hash could pull another user's image bytes. Require
    # auth and verify ownership via the gallery row (when one exists).
    try:
        from src.auth_helpers import get_current_user
        from core.database import SessionLocal as _SL, GalleryImage as _GI
        _user = get_current_user(request)
        if _user:
            _db = _SL()
            try:
                _row = _db.query(_GI).filter(_GI.filename == filename).first()
                # Generated-but-not-yet-imported images have no row → allow.
                # Row exists with a different owner → 404 (don't confirm existence).
                if _row is not None and _row.owner and _row.owner != _user:
                    raise HTTPException(status_code=404, detail="Image not found")
            finally:
                _db.close()
    except HTTPException:
        raise
    except Exception as _e:
        logger.warning("Image ownership verification failed for %r", filename, exc_info=_e)
        # `B1922`: a check that could not be made is a refusal. This fell
        # through and served the file, so a database error opened every image.
        raise HTTPException(status_code=503, detail="Image ownership could not be verified")
    ext = filename.rsplit('.', 1)[-1].lower()
    mime = {
        "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "webp": "image/webp", "gif": "image/gif",
        "mp4": "video/mp4", "mov": "video/quicktime", "webm": "video/webm",
        "mkv": "video/x-matroska", "m4v": "video/mp4",
    }.get(ext, "application/octet-stream")
    # Generated-image filenames are content hashes → the bytes for a given
    # filename never change. Cache them hard so the gallery doesn't
    # re-download every full-size image each time it's opened. `immutable`
    # tells the browser it never needs to revalidate within the max-age.
    # `B1922`: `private`, so only that browser does; a shared cache in front
    # of the app never hands one person's image to another.
    return FileResponse(
        str(img_path),
        media_type=mime,
        headers=GENERATED_IMAGE_HEADERS,
    )

# ========= YOUTUBE INIT =========
from services.youtube import init_youtube
init_youtube()

# ========= RAG (vector document RAG) =========
# VectorRAG (ChromaDB-backed personal-document semantic search). Initialized
# lazily via get_rag_manager() — returns None if ChromaDB isn't reachable
# (no server running on the configured host:port), in which case personal-doc
# routes return a clean 503 instead of busy-retrying every request.
#
# Note: this was previously hardcoded off because chromadb 1.4.1 / pydantic
# 2.12 were mutually incompatible at the time. With the current pins
# (chromadb 1.5.x + pydantic 2.13.x) the init works and Personal Docs
# (POST /api/personal/add_directory etc.) is functional again.
from src.rag_singleton import get_rag_manager
rag_manager = get_rag_manager()
rag_available = rag_manager is not None
if rag_available:
    logger.info("Vector document RAG initialized")
else:
    logger.info(
        "Vector document RAG not available at startup "
        "(ChromaDB may not be reachable yet — routes will retry lazily)"
    )

# ========= IMPORT CONFIG =========
# `B550`: imported for its one effect — the data directories exist — now that
# the `config` object it used to export (36 fields nothing read) is gone.
import src.config  # noqa: F401

# ========= COMPONENT INITIALIZATION =========
from src.app_initializer import initialize_managers

components = initialize_managers(BASE_DIR, rag_manager)

session_manager   = components["session_manager"]
from src.assistant_log import set_session_manager as _set_asst_sm
_set_asst_sm(session_manager)
# Set the global session manager singleton (used by core.models.Session.add_message)
from core.models import set_session_manager_instance
set_session_manager_instance(session_manager)
app.state.session_manager = session_manager
memory_manager    = components["memory_manager"]
memory_vector     = components.get("memory_vector")
upload_handler    = components["upload_handler"]
app.state.upload_handler = upload_handler
personal_docs_mgr = components["personal_docs_manager"]
app.state.personal_docs_manager = personal_docs_mgr
api_key_manager   = components["api_key_manager"]
preset_manager    = components["preset_manager"]
chat_processor    = components["chat_processor"]
research_handler  = components["research_handler"]
app.state.research_handler = research_handler
chat_handler      = components["chat_handler"]
model_discovery   = components["model_discovery"]
skills_manager    = components["skills_manager"]

# TTS
from services.tts import get_tts_service

tts_service = get_tts_service()
logger.info("TTS service initialized (provider managed via admin settings)")

# ========= EXCEPTION HANDLERS =========
@app.exception_handler(SessionNotFoundError)
async def session_not_found_handler(request: Request, exc: SessionNotFoundError):
    return JSONResponse(status_code=404, content={"error": "SESSION_NOT_FOUND", "message": str(exc)})

@app.exception_handler(InvalidFileUploadError)
async def invalid_file_upload_handler(request: Request, exc: InvalidFileUploadError):
    return JSONResponse(status_code=400, content={"error": "INVALID_FILE_UPLOAD", "message": str(exc)})

@app.exception_handler(LLMServiceError)
async def llm_service_error_handler(request: Request, exc: LLMServiceError):
    return JSONResponse(status_code=502, content={"error": "LLM_SERVICE_ERROR", "message": str(exc)})

@app.exception_handler(WebSearchError)
async def web_search_error_handler(request: Request, exc: WebSearchError):
    return JSONResponse(status_code=502, content={"error": "WEB_SEARCH_ERROR", "message": str(exc)})

# `P23-07` (`PERF-M-2`): a held SQLite lock is a 503 with a sentence, not a bare 500.
from core.database import install_database_busy_answer
install_database_busy_answer(app)

# ========= WEBHOOK MANAGER =========
from src.webhook_manager import WebhookManager

webhook_manager = WebhookManager(api_key_manager=api_key_manager)

# ========= INCLUDE ROUTERS =========

# Auth
auth_router = setup_auth_routes(auth_manager)
app.include_router(auth_router)
# `B2552`: the people directory the pickers ask.
from routes.people_routes import setup_people_routes
app.include_router(setup_people_routes(auth_manager))
# `B2553`: groups of people.
from routes.group_routes import setup_group_routes
app.include_router(setup_group_routes(auth_manager))
# `B2554`: Admin > Access review, every share on this Pantheon.
from routes.access_routes import setup_access_routes
app.include_router(setup_access_routes(auth_manager))
# `B2745`, `B2747`: the audit trail an admin reads, checks and sends to a SIEM.
from routes.audit_routes import setup_audit_routes
app.include_router(setup_audit_routes())
# `B2555`. Each person's inbox: mentions and shares, pushed and mailed as
# they choose, held through their quiet hours.
from routes.notification_routes import setup_notification_routes
app.include_router(setup_notification_routes())


@app.post("/api/activity/heartbeat")
async def activity_heartbeat(request: Request):
    # `P23-07` (C-IDLE): the tab's interval beat says `{"idle": true}` and holds
    # nothing back; a beat from input, focus or the tab coming forward does.
    # The whole answer is `on_heartbeat`'s, so the tests drive what this runs.
    from src.interactive_gate import on_heartbeat

    return await on_heartbeat(
        await request.body(), task_scheduler.stop_background_tasks_for_foreground)


# Uploads
from routes.upload_routes import setup_upload_routes
upload_router, upload_cleanup_func = setup_upload_routes(upload_handler)
app.include_router(upload_router)
upload_cleanup_task = None

# Emoji SVG proxy (same-origin, lazy-cached Twemoji) — lets the chat render
# emojis as flat SVG instead of system color glyphs.
from routes.emoji_routes import setup_emoji_routes
app.include_router(setup_emoji_routes())
from routes.image_proxy_routes import setup_image_proxy_routes
app.include_router(setup_image_proxy_routes())

# Sessions
from routes.session_routes import setup_session_routes
# `B2157`: the routes read `REQUEST_TIMEOUT` and nothing else; the server's
# `OPENAI_API_KEY` and `SESSIONS_FILE` rode along unread since `B1453`.
session_config = {"REQUEST_TIMEOUT": REQUEST_TIMEOUT}
app.include_router(setup_session_routes(
    session_manager,
    session_config,
    webhook_manager=webhook_manager,
    upload_handler=upload_handler,
))

# `B2561`: a chat shared as a read-only copy.
from routes.chat_snapshot_routes import setup_chat_snapshot_routes
app.include_router(setup_chat_snapshot_routes(session_manager))
from routes.chat_participant_routes import setup_chat_participant_routes   # `B2562`
app.include_router(setup_chat_participant_routes(session_manager))

# `B2405`: tags on a person's chats.
from routes.tag_routes import setup_tag_routes
app.include_router(setup_tag_routes(memory_manager))   # `B2408`
from routes.label_routes import setup_label_routes
app.include_router(setup_label_routes(session_manager, memory_manager, memory_vector))   # `B2411` / `B2421`

# Admin Danger Zone wipes (Settings → System → Danger Zone)
from routes.admin_wipe.admin_wipe_routes import setup_admin_wipe_routes
app.include_router(setup_admin_wipe_routes(session_manager))

# Memory
from routes.memory.memory_routes import setup_memory_routes
memory_router = setup_memory_routes(memory_manager, session_manager, memory_vector=memory_vector)
app.include_router(memory_router)
from routes.skills_routes import setup_skills_routes
app.include_router(setup_skills_routes(skills_manager))

# Chat
from routes.chat_routes import setup_chat_routes
app.include_router(setup_chat_routes(
    session_manager, chat_handler, chat_processor,
    memory_manager, research_handler, upload_handler,
    memory_vector=memory_vector,
    webhook_manager=webhook_manager,
    skills_manager=skills_manager,
))

# Research (background deep-research tasks)
from routes.research.research_routes import setup_research_routes
app.include_router(setup_research_routes(research_handler, session_manager=session_manager))

# History
from routes.history.history_routes import setup_history_routes
app.include_router(setup_history_routes(session_manager, upload_handler=upload_handler))

# Search
from routes.search.search_routes import setup_search_routes
app.include_router(setup_search_routes())

# Presets
from routes.preset_routes import setup_preset_routes
app.include_router(setup_preset_routes(preset_manager))

# Diagnostics
from routes.diagnostics_routes import setup_diagnostics_routes
app.include_router(setup_diagnostics_routes(rag_manager, rag_available, research_handler, memory_vector))

# Cleanup
from routes.cleanup.cleanup_routes import setup_cleanup_routes
app.include_router(setup_cleanup_routes(session_manager))

# Personal docs
from routes.personal_routes import setup_personal_routes
app.include_router(setup_personal_routes(personal_docs_mgr, rag_manager, rag_available))

# Embedding model management
from routes.embedding_routes import setup_embedding_routes
app.include_router(setup_embedding_routes())

# Models
from routes.model_routes import setup_model_routes
app.include_router(setup_model_routes(model_discovery))

# GitHub Copilot device-flow login
from routes.copilot_routes import setup_copilot_routes
app.include_router(setup_copilot_routes())

# ChatGPT Subscription device-flow login
from routes.chatgpt_subscription_routes import setup_chatgpt_subscription_routes
app.include_router(setup_chatgpt_subscription_routes())

# TTS
from routes.tts_routes import setup_tts_routes
app.include_router(setup_tts_routes(tts_service))

# STT
from services.stt import get_stt_service
stt_service = get_stt_service()
from routes.stt_routes import setup_stt_routes
app.include_router(setup_stt_routes(stt_service))
logger.info("STT service initialized (provider managed via settings)")

# Documents (artifacts/canvas)
from routes.document.document_routes import setup_document_routes
document_router = setup_document_routes(session_manager, upload_handler)
app.include_router(document_router)

# Signatures (reusable image stamps)
from routes.signature_routes import setup_signature_routes
app.include_router(setup_signature_routes())

# Gallery (image library)
from routes.gallery.gallery_routes import setup_gallery_routes
app.include_router(setup_gallery_routes())

# Persisted image-editor drafts (server-backed projects)
from routes.editor_draft_routes import setup_editor_draft_routes
app.include_router(setup_editor_draft_routes())

# Scheduled tasks + event bus
from src.task_scheduler import TaskScheduler
task_scheduler = TaskScheduler(session_manager)
from src.event_bus import set_task_scheduler
set_task_scheduler(task_scheduler)
from src import account_work
account_work.listen(app.state)
from routes.task.task_routes import setup_task_routes
app.include_router(setup_task_routes(task_scheduler))
# `P22-05`…`P22-08`. A workflow's document, versions, switch, runs and step test.
from routes.workflow.workflow_routes import setup_workflow_routes
app.include_router(setup_workflow_routes(task_scheduler))
# `P24-03`. The Agents hall: the catalogue, hires, and their reports.
from routes.agent_routes import setup_agent_routes
app.include_router(setup_agent_routes(task_scheduler))
# `P25-02`. Git, per account.
from routes.git_routes import setup_git_routes
app.include_router(setup_git_routes())

from routes.assistant_routes import setup_assistant_routes
app.include_router(setup_assistant_routes(task_scheduler))
# Apollo: the pane's tasks, open loops and what Apollo knows.
from routes.apollo_routes import setup_apollo_routes
app.include_router(setup_apollo_routes())
# Pantheon Boards: the Kanban inside Apollo, and its standalone view (B2465).
from routes.board_routes import setup_board_routes
app.include_router(setup_board_routes())

# Calendar (CalDAV)
from routes.calendar_routes import setup_calendar_routes
calendar_router = setup_calendar_routes(upload_handler=upload_handler)
app.include_router(calendar_router)

# Shell (user-facing command execution)
from routes.shell_routes import setup_shell_routes
app.include_router(setup_shell_routes())

# Forge (model download/serve/cache, cookbook state sync)
from routes.cookbook_routes import setup_cookbook_routes
app.include_router(setup_cookbook_routes())

from routes.workspace_routes import setup_workspace_routes
app.include_router(setup_workspace_routes())
# `code-ide` P2 (`B2321`): the Code surface — a project in the caller's own
# workstation, its files, find in files and what changed in it.
from routes.code_routes import setup_code_routes
app.include_router(setup_code_routes())
# `code-ide` P20 (`B2434`): the Code page as an MCP server for any model.
from routes.mcp_code_routes import setup_mcp_code_routes
app.include_router(setup_mcp_code_routes())

# The workstation (`P20-02`): status for anyone signed in, Check now for an
# admin, and Reset my workstation for whoever may use it.
from routes.workstation_routes import setup_workstation_routes
app.include_router(setup_workstation_routes())
# `D-2026-10-31-01`. The live desktop's web client: KasmVNC's, unpacked into the
# image from the workstation's own pinned package and served from here, under
# `/api/` so it is behind the session like the routes above (`src/desktop_client.py`).
from src.desktop_client import PREFIX as _DESKTOP_CLIENT_PREFIX, DesktopClientFiles
app.mount(_DESKTOP_CLIENT_PREFIX, DesktopClientFiles(), name="desktop-client")

# Hardware model fitting (cookbook "What Fits?" tab)
from routes.hwfit_routes import setup_hwfit_routes
app.include_router(setup_hwfit_routes())

# Model A/B Comparison
from routes.compare.compare_routes import setup_compare_routes
app.include_router(setup_compare_routes(session_manager))

# User Preferences
from routes.prefs_routes import setup_prefs_routes
app.include_router(setup_prefs_routes())
from routes.reasoning_cache_routes import setup_reasoning_cache_routes
app.include_router(setup_reasoning_cache_routes())   # `B2242`, the Cache page

# Backup (export/import user data)
from routes.backup_routes import setup_backup_routes
app.include_router(setup_backup_routes(memory_manager, preset_manager, skills_manager))

from routes.font_routes import setup_font_routes
app.include_router(setup_font_routes())


# MCP (Model Context Protocol)
from src.mcp_manager import McpManager
from src.agent_tools import set_mcp_manager
from routes.mcp.mcp_routes import setup_mcp_routes

mcp_manager = McpManager()
set_mcp_manager(mcp_manager)
app.include_router(setup_mcp_routes(mcp_manager))
logger.info("MCP routes initialized")

# AI Interaction tools (debates, pipelines, self-managing AI, UI control)
# `B1545`: no RAG setter — the tools that search the index ask
# `rag_singleton` (`get_rag_manager` / `rag_instance`), the one copy.
from src.ai_interaction import set_session_manager as set_ai_session_manager, set_memory_manager as set_ai_memory_manager
set_ai_session_manager(session_manager)
set_ai_memory_manager(memory_manager, memory_vector)
logger.info("AI interaction tools initialized (session, memory, UI control)")

# Webhooks
from routes.webhook.webhook_routes import setup_webhook_routes
app.include_router(setup_webhook_routes(webhook_manager, auth_manager, session_manager, api_key_manager))

# API Tokens
from routes.api_token_routes import setup_api_token_routes
app.include_router(setup_api_token_routes())

logger.info("Webhook & API token routes initialized")

# Notes (Google Keep-style notes/todos)
from routes.note.note_routes import setup_note_routes
app.include_router(setup_note_routes(task_scheduler, upload_handler=upload_handler))

# Email
from routes.email_routes import setup_email_routes
email_router = setup_email_routes()
app.include_router(email_router)

# Codex integration — HTTP surface for the Codex plugin/MCP bridge. Reuses
# api_token scopes (todos:read|write, email:read|draft|send) so external
# Codex sessions can only touch the data the user explicitly allowed. Mounted
# AFTER email so the codex_routes can borrow the email router for shared
# search/threading helpers.
from routes.codex_routes import setup_codex_routes, setup_claude_routes
app.include_router(setup_codex_routes(
    email_router=email_router,
    memory_router=memory_router,
    calendar_router=calendar_router,
    document_router=document_router,
))
app.include_router(setup_claude_routes())

# `P26-04` / `P26-05`: the Design window's design systems.
from routes.design_routes import setup_design_routes
app.include_router(setup_design_routes())

# `P27-03`: each person's own vault, before the server's Bitwarden link.
from routes.vault_mine_routes import setup_vault_mine_routes
app.include_router(setup_vault_mine_routes())

from routes.vault.vault_routes import setup_vault_routes
app.include_router(setup_vault_routes())

# `B1475`: each person's own networks, and the admin's view of everyone's.
from routes.person_network_routes import setup_person_network_routes
app.include_router(setup_person_network_routes())

# `B2595`: the Prometheus and Grafana sources the agent's telemetry tool reads.
from routes.telemetry_routes import setup_telemetry_routes
app.include_router(setup_telemetry_routes())

# `B2660`: the hosts Apollo may reach to diagnose (Settings → Host access).
from routes.host_routes import setup_host_routes
app.include_router(setup_host_routes())
# `B2721`: each person's own map of their infrastructure (Settings → My
# infrastructure).
from routes.infra_routes import setup_infra_routes
app.include_router(setup_infra_routes())
from routes.access_ask_routes import setup_access_ask_routes   # `B3040`
app.include_router(setup_access_ask_routes())
# `B2597`: the doors telemetry is pushed through, to the bundled Prometheus.
from routes.telemetry_ingest_routes import setup_telemetry_ingest_routes
app.include_router(setup_telemetry_ingest_routes())
# `B2598`: alerts handed in by Alertmanager or Grafana, and what is firing.
from routes.telemetry_alert_routes import setup_telemetry_alert_routes
app.include_router(setup_telemetry_alert_routes(auth_manager))

# Contacts (CardDAV)
from routes.contacts.contacts_routes import setup_contacts_routes
app.include_router(setup_contacts_routes())

from companion import setup_companion_routes
app.include_router(setup_companion_routes())

# Web Push to a person's own phone and desktop, and the tool approval on its
# lock screen (`B1830`, `src/web_push.py`)
from routes.push_routes import setup_push_routes
app.include_router(setup_push_routes())

# ========= ROUTES (kept in app.py) =========

@app.get("/")
async def serve_index(request: Request):
    # `B262`: the path comes from `ROUTE_OWNED_STATIC_PAGES`, the same table
    # the `/static` mount reads to know this document has a route.
    static_path = route_owned_page("index.html")
    if os.path.exists(static_path):
        return serve_html_with_nonce(request, static_path)
    # No static bundle — fall back to a root-level index.html if one is shipped.
    # If neither exists, serve_html_with_nonce logs it and returns a generic 500:
    # a missing index.html is a broken deployment (server fault), not a client
    # "not found". This keeps the app-shell route consistent with the other
    # bundled-template routes instead of mislabelling the fault as a 404.
    return serve_html_with_nonce(request, abs_join(BASE_DIR, "index.html"))

@app.get("/notes")
async def serve_notes(request: Request):
    return await serve_index(request)

@app.get("/calendar")
async def serve_calendar(request: Request):
    return await serve_index(request)

# Per-tool deep-link routes — all serve the same SPA, the JS auto-opens
# the matching modal based on window.location.pathname. Each route also
# gets a unique favicon + page title via inline script in index.html so
# bookmarks render with tool-specific icons.
@app.get("/cookbook")
async def serve_cookbook(request: Request):
    return await serve_index(request)

@app.get("/email")
async def serve_email(request: Request):
    return await serve_index(request)

@app.get("/memory")
async def serve_memory(request: Request):
    return await serve_index(request)

@app.get("/gallery")
async def serve_gallery(request: Request):
    return await serve_index(request)

@app.get("/tasks")
async def serve_tasks(request: Request):
    return await serve_index(request)

@app.get("/library")
async def serve_library(request: Request):
    return await serve_index(request)


# `P23-01` (NAV-M-8). Every window has a URL: the app writes the top window's
# path as it opens (`static/js/backStack.js`, `ROUTES`), and a reload or a link
# has to land on the app, not on a raw `{"detail":"Not Found"}` — which is what
# `/settings`, `/skills`, `/workbench`, `/research`, `/compare`, `/theme` and
# `/brain` answered. The eight routes above stay as they are; these are the
# rest, plus one level below each for a window's tab (`/settings/shortcuts`,
# `/workbench/integrations`, `/brain/rag`). Only these names: a path nobody
# draws still answers 404, and nothing here can shadow a route registered
# after it. `/memory` and `/cookbook` stay the spellings the bookmarks have;
# `/brain` and `/forge` are the names a person reads.
PAGE_ROUTES = (
    "notes", "calendar", "cookbook", "forge", "email", "memory", "brain",
    "gallery", "tasks", "library", "settings", "skills", "workbench",
    "research", "theme", "compare", "agents",
)
_PAGE_ROUTES_ALREADY_SERVED = {"notes", "calendar", "cookbook", "email", "memory",
                               "gallery", "tasks", "library"}


async def serve_app_page(request: Request):
    """The app, at a window's URL; the browser opens the window."""
    return await serve_index(request)


async def serve_app_page_tab(request: Request, tab: str):
    """The app, at a window's tab's URL (`/settings/shortcuts`)."""
    return await serve_index(request)


for _page in PAGE_ROUTES:
    if _page not in _PAGE_ROUTES_ALREADY_SERVED:
        app.add_api_route(f"/{_page}", serve_app_page, methods=["GET"], include_in_schema=False)
    app.add_api_route(f"/{_page}/{{tab}}", serve_app_page_tab, methods=["GET"], include_in_schema=False)

@app.get("/backgrounds")
async def serve_backgrounds(request: Request):
    """The background sandbox page is not shipped in this build.

    A deployment that drops `static/backgrounds.html` in is served it here.
    Nothing in this repository ships that file, so this route answers 404 and
    names what is missing.
    \f
    **`B210`.** This docstring opened with *"Sandbox page for prototyping
    background effects"* until 2026-09-16, and FastAPI publishes a route's
    docstring as its `description` in `/openapi.json` — so the sentence was
    not an internal note, it was a served claim, rendered in the API browser
    at `/docs` and read by `src/tools/system.py`'s endpoint discovery. It
    described a page that `git log --all -- static/backgrounds.html` finds in
    **none** of this repository's 167 commits and no deletion commit names.
    `Law 1` protects a behaviour that exists; a claim that something exists
    when it never has is not a behaviour, it is a false statement, and the
    fix for a false statement is to correct it.

    Writing the page was the other option and was declined. The two surviving
    prototypes of this family — `static/wave-variants.html` and
    `static/whirlpool-variants.html` — say in their own first comment that
    they are developer sandboxes the app does not link to, each a single
    self-contained inline block with its own copy of the styling. A third one
    for the seven canvas animators in `static/js/theme.js` would either copy
    them, which `D-2026-08-26-03` makes worse than having no sandbox at all
    (a copy that drifts from the protected originals), or import the real
    module, which is a new served document on a route, an eleventh entry in a
    precache list `B57` derives, and a page to keep in step forever — for a
    tool with no user outside development. If someone wants it later, this
    route serves the page the moment the file exists — nothing has to change
    here for that.

    `B140`. The page is **optional and this build does not ship it** —
    `static/backgrounds.html` is in no commit of this repository, no page or
    module links to `/backgrounds`, and `H21` re-measured that three times.
    The route still served it through `serve_html_with_nonce`, whose contract
    is that a missing template is a broken deployment: every request to an
    unauthenticated route wrote a `logger.exception` with a stack trace into
    5xx alerting and answered `{"detail":"Internal server error"}`.

    The route is **not removed** (`Law 1`): a deployment that drops the
    sandbox page in is served it, exactly as before. What changes is the
    answer when it is absent — a 404 naming the file it wants, which is what
    that state actually is, instead of a 500 claiming the server is broken.
    The name is repo-relative on purpose. This docstring read "No auth
    required" until 2026-09-16, which described the *handler* and not the path:
    `/backgrounds` is in neither `AUTH_EXEMPT_EXACT` nor the `/static` prefix,
    so with `AUTH_ENABLED=true` `AuthMiddleware` gates it like any other page —
    and with auth off anyone who can reach the app can reach this. Either way a
    reply from here must not hand out the deployment's absolute paths.
    Whether to write the page at all was the product decision `B140` left
    open; `B210` closed it above, as "not shipped, and the documents that said
    otherwise now say so".
    """
    page = route_owned_page("backgrounds.html")
    if not os.path.isfile(page):
        raise HTTPException(404, "static/backgrounds.html is not shipped in this build")
    return serve_html_with_nonce(request, page)


def _developer_sandbox(filename: str):
    """The route for one of `DEVELOPER_SANDBOX_PAGES` (`B370`).

    Not exempt, so `AuthMiddleware` asks for a session exactly as it does for
    `/` — the gate the mount could not give these pages. Served through
    `serve_html_with_nonce`, so the page's one inline block is authorised from
    its own bytes as the mount authorised it (`B211`) and the page still runs.
    A build that strips the file answers 404 naming it, not a 500 (`B140`'s
    lesson, same as `/backgrounds`).
    """
    async def serve_developer_sandbox(request: Request):
        page = route_owned_page(filename)
        if not os.path.isfile(page):
            raise HTTPException(404, f"static/{filename} is not shipped in this build")
        return serve_html_with_nonce(request, page)

    serve_developer_sandbox.__name__ = "serve_" + filename.removesuffix(".html").replace("-", "_")
    return serve_developer_sandbox


# One route per entry, read from the table the mount reads (`Law 13`), so a
# sandbox cannot be redirected to a route nobody registered. Out of the
# OpenAPI document on purpose: that document is what `src/tools/system.py`'s
# endpoint discovery reads, and a page for picking a loader's shape is not an
# endpoint the agent should be offered.
for _sandbox_file, _sandbox_route in DEVELOPER_SANDBOX_PAGES.items():
    app.add_api_route(_sandbox_route, _developer_sandbox(_sandbox_file),
                      methods=["GET"], include_in_schema=False)

@app.get("/python-sandbox", include_in_schema=False)
async def serve_python_sandbox(request: Request):
    """`B1474`. The opaque-origin frame a Python block runs in, for anyone
    signed in (`core/middleware.py` gives it `sandbox allow-scripts`)."""
    return serve_html_with_nonce(request, route_owned_page("python-sandbox.html"))


@app.get("/login")
async def serve_login(request: Request):
    # Always the sign-in page: with no account yet it asks for the admin
    # account. It redirected to `/` while auth could be off (`D-2026-10-07-02`).
    return serve_html_with_nonce(request, route_owned_page("login.html"))


# ========= API BROWSER (`B212`) =========
# FastAPI's own `/docs` and `/redoc` are off at the constructor above, and
# these replace them. What changed and why, measured 2026-09-16 against the
# real app:
#
#   * `/docs` named `cdn.jsdelivr.net` twice and `fastapi.tiangolo.com` once;
#     `/redoc` named `cdn.jsdelivr.net`, `fonts.googleapis.com` and
#     `fastapi.tiangolo.com`. No request left — `default-src 'self'`,
#     `font-src 'self'` and `img-src 'self' data: blob:` refused all of them —
#     so this was never a live leak. It was a **published intent to fetch from
#     three hosts nobody chose**, sitting in the one part of the served surface
#     the CDN scan could not see, because that scan read `static/**` and these
#     documents are generated by a library at request time.
#
#   * The Swagger page has never rendered in this repository. Its bootstrap is
#     an inline `<script>` with no nonce attribute, and the app CSP has named a
#     nonce or a hash since the fork baseline (`fff72ec`) — a `script-src`
#     naming either refuses every inline block it does not name. So there is no
#     working behaviour here to preserve and none to lose: vendoring the two
#     assets and hashing the bootstrap makes `/docs` work for the first time,
#     which is an addition (`Law 1`).
#
#   * `/redoc` is the one that DID work at the baseline — its only script is
#     external and `script-src` allowed jsDelivr until `P16-07`. It is not
#     restored here and the reason is stated rather than waved at: the
#     `redoc.standalone.js` bundle builds its search index in
#     `new Worker(URL.createObjectURL(new Blob(…)))`, and `worker-src` falls
#     back through `child-src` to `default-src 'self'`, so a `blob:` worker is
#     refused; it also carries an Ajv `new Function(…)` code path, which needs
#     `'unsafe-eval'`. Both would mean widening the policy, and the policy does
#     not widen. So `/redoc` keeps its route and answers honestly — the
#     `B140` shape — instead of shipping 1.1 MB under a policy that refuses
#     part of it. `B261` weighed vendoring it anyway and decided against:
#     one API browser is enough, the 404 is the answer and not a placeholder,
#     and the reasoning is in `serve_redoc`'s own docstring below.


def _swagger_docs_html(request: Request) -> str:
    """FastAPI's own docs page, with every URL pointing at this origin.

    Built by `fastapi.openapi.docs.get_swagger_ui_html` rather than by a
    template of ours (`Law 14`): the page is FastAPI's, the parameters are
    FastAPI's, and the only edits are the three URLs that used to leave.
    `openapi_url` is taken from the app so a `root_path` deployment keeps
    working.
    """
    from fastapi.openapi.docs import get_swagger_ui_html

    return get_swagger_ui_html(
        openapi_url=app.openapi_url,
        title=f"{app.title} - Swagger UI",
        oauth2_redirect_url=app.swagger_ui_oauth2_redirect_url,
        # Vendored by `scripts/fetch-swagger-ui.py`, hashes pinned in
        # `static/lib/swagger-ui/MANIFEST.json`. The stylesheet's every `url()`
        # is a `data:` URI, so the page needs nothing from `font-src`.
        swagger_js_url="/static/lib/swagger-ui/swagger-ui-bundle.js",
        swagger_css_url="/static/lib/swagger-ui/swagger-ui.css",
        # Was `https://fastapi.tiangolo.com/img/favicon.png`. This app has its
        # own icon and it is already served.
        swagger_favicon_url="/static/icons/icon-192.png",
    ).body.decode("utf-8")


@app.get("/docs", include_in_schema=False)
async def serve_swagger_ui(request: Request):
    """The interactive API browser, served from this origin.

    The inline bootstrap is authorised the way `B141` authorises the app's
    own inline blocks: a `'sha256-…'` over exactly those bytes, derived from
    the document being served and written down nowhere. Not `'unsafe-inline'`,
    which a browser ignores anyway whenever a hash source is present, and which
    would read safe while behaving safe only until the hashes went away.
    """
    return serve_generated_html(request, _swagger_docs_html(request))


@app.get("/docs/oauth2-redirect", include_in_schema=False)
async def serve_swagger_ui_oauth2_redirect(request: Request):
    """Swagger's OAuth2 callback page — 3,012 bytes of inline script.

    A fourth route `B212` did not name and the same defect: FastAPI mounts it
    alongside `/docs`, it is all inline script, and it was refused. Kept rather
    than dropped (`Law 1`) — the Authorize dialog needs somewhere to land the
    moment this app's schema grows an OAuth2 security scheme — and now hashed
    like the page that opens it.
    """
    from fastapi.openapi.docs import get_swagger_ui_oauth2_redirect_html

    return serve_generated_html(
        request, get_swagger_ui_oauth2_redirect_html().body.decode("utf-8")
    )


@app.get("/redoc", include_in_schema=False)
async def serve_redoc(request: Request):
    """This app ships one API browser, and it is at `/docs`.

    `/redoc` is kept as a route so a build that vendors ReDoc serves it from
    here, and answers 404 naming `/docs` until one does.
    \f
    **`B261` decided it, 2026-09-16: one API browser is enough.** ReDoc did
    work at the fork baseline — its only script is external and `script-src`
    named `cdn.jsdelivr.net` then — and `P16-07` removed that host for
    Pyodide's sake and took ReDoc with it without noticing. `B212` measured
    why it cannot simply be restored, in the published bundle:
    `redoc.standalone.js` builds its search index in
    `new Worker(URL.createObjectURL(new Blob(…)))`, which `default-src 'self'`
    refuses through the `worker-src` → `child-src` fallback, and it carries an
    Ajv `new Function(…)` path that needs `'unsafe-eval'`.

    **The two ways back were both weighed and both declined.**

    *Widen the policy.* Not negotiable and not proposed. `'unsafe-eval'` is in
    `.pantheon/FORBIDDEN.md` Part 2. `worker-src 'self' blob:` scoped to this
    one response is the smaller of the two and is still a real loosening: a
    `blob:` worker is the standard way a script that has got onto a page runs
    code the policy did not hash, and this app's `script-src` is
    `'self' 'wasm-unsafe-eval'` plus per-document `'sha256-…'` sources
    precisely so that nothing unhashed runs. Spending that on a second
    renderer of a schema `/docs` already renders is a bad trade at any price.

    *Vendor it and measure whether the worker is reachable.* Whether ReDoc
    needs the worker to render a spec — it may be search-only — and whether
    the Ajv path is dead in the standalone build cannot be answered by reading
    the bundle; it needs a browser, and no agent in this project has one.
    "Ship 1.1 MB of third-party JavaScript, then find out in production which
    half of it the policy refuses" is not a measurement, and a half-working
    API browser is worse than an honest 404 because its failure is silent.

    **What is lost is small and is named.** ReDoc is a three-pane read-only
    renderer of the same `/openapi.json` that `/docs` renders interactively,
    and `/docs` is vendored, served from this origin, and hashed. A reader who
    wants ReDoc's layout can point their own copy at `/openapi.json`.
    """
    raise HTTPException(
        404,
        "This build ships one API browser and it is at /docs. ReDoc is not "
        "vendored: it renders its search index in a blob: worker and carries "
        "a new Function() code path, and this app's Content-Security-Policy "
        "grants neither. The same schema is at /openapi.json.",
    )


@app.get("/api/version")
async def get_version():
    """The release line and, beside it, the commit the build was stamped with.

    `B453`. `commit` is `null` on a build nobody stamped (a native install, a
    `docker compose build` with no `PANTHEON_BUILD_COMMIT`): it says so rather
    than guessing. One version string still (`tests/test_one_version_string.py`)."""
    from src.constants import APP_VERSION, build_commit
    return {"version": APP_VERSION, "commit": build_commit()}

@app.get("/api/health")
async def health_check() -> Dict[str, str]:
    return {"status": "healthy", "timestamp": datetime.now(timezone.utc).isoformat()}

@app.post("/api/client-perf")
async def client_perf(request: Request):
    """Low-volume frontend timing reports for stalls that happen before SSE logs."""
    try:
        data = await request.json()
    except Exception:
        data = {}
    try:
        kind = str(data.get("type") or "client").replace("\n", " ")[:80]
        total_ms = float(data.get("total_ms") or 0)
        stages = data.get("stages") if isinstance(data.get("stages"), list) else []
        stage_txt = " ".join(
            f"{str(s.get('name') or '')[:40]}={float(s.get('delta_ms') or 0):.0f}ms"
            for s in stages[:20]
            if isinstance(s, dict)
        )
        extra = str(data.get("extra") or "").replace("\n", " ")[:200]
        logging.getLogger("app.client_perf").warning(
            "client_perf type=%s total=%.0fms %s%s",
            kind,
            total_ms,
            stage_txt,
            f" extra={extra}" if extra else "",
        )
    except Exception:
        logging.getLogger("app.client_perf").debug("client_perf log failed", exc_info=True)
    return {"ok": True}

@app.get("/api/ready")
async def readiness_check(request: Request) -> JSONResponse:
    """Readiness / integrity self-check — DB, data dir, local-first storage.

    Unlike /api/health (liveness), this returns 503 unless every critical
    subsystem is whole, so an orchestrator can gate traffic on real readiness.

    `B441`. It answers before a sign-in (`AUTH_EXEMPT_EXACT`), because the
    caller it was written for is an orchestrator's probe and cannot sign in —
    it answered that probe 401 until 2026-10-26. A caller with no session is
    told the verdict and nothing else: the full report carries the data
    directory's path and a failing database's own error text, which say more
    about the box than a stranger at the port needs. Signed in, it is whole.
    """
    from src.readiness import check_readiness
    result = await asyncio.to_thread(check_readiness, auth_manager)
    status = 200 if result.get("ready") else 503
    token = request.cookies.get(SESSION_COOKIE)
    if not (token and auth_manager.get_username_for_token(token)):
        return JSONResponse(status_code=status, content={"ready": bool(result.get("ready"))})
    return JSONResponse(status_code=status, content=result)

@app.get("/api/runtime")
async def runtime_info() -> Dict[str, object]:
    # `B2472`: the one container test, which knows Podman.
    from src.host_docker_access import running_in_container
    in_docker = running_in_container()
    ollama_url = (
        os.getenv("OLLAMA_BASE_URL")
        or os.getenv("OLLAMA_URL")
        or ("http://host.docker.internal:11434/v1" if in_docker else "http://127.0.0.1:11434/v1")
    )
    return {
        "in_docker": in_docker,
        "ollama_base_url": ollama_url,
    }

# ========= LIFECYCLE =========

#: How many pieces of blocking work (a file read, a query, a page fetched for
#: a chat) run side by side in worker threads. Python's own number follows the
#: processors, eight on a small machine, and most of these only wait: a few slow
#: addresses would hold up everybody's files and queries. What is heavy, like a
#: picture opened to all its pixels, keeps a smaller limit of its own.
WORKER_THREADS = 64

#: How long a worker thread that computes may keep the interpreter to itself
#: while the event loop waits for it. Python's own answer is five milliseconds,
#: and the loop lets go each time it touches a socket: with threads busy it
#: waited that long again for every request, every query's hand-back and every
#: word of every reply. Measured with `scripts/load_suite.py` at 100 people,
#: this alone more than halved how late each of them was, on the same work.
THREAD_TURN = 0.0005


@asynccontextmanager
async def _lifespan(app):
    """Modern lifespan context manager replacing deprecated @app.on_event."""
    sys.setswitchinterval(THREAD_TURN)
    # The loop keeps this for `asyncio.to_thread`, and waits for its threads
    # and lets them go when the loop itself closes, after the shutdown below.
    asyncio.get_running_loop().set_default_executor(
        ThreadPoolExecutor(WORKER_THREADS, thread_name_prefix="pantheon-work"))
    # ── STARTUP ──
    from src import agent_runs
    agent_runs.wind_down_when_stopped()   # `B2944`
    await _startup_event()
    yield
    # ── SHUTDOWN ──
    await _shutdown_event()

app.router.lifespan_context = _lifespan


async def _startup_event():
    global upload_cleanup_task
    logger.info("Application starting up...")
    webhook_manager.set_loop(asyncio.get_running_loop())
    # Accounts and saved secrets, said at startup rather than discovered at the
    # first sign-in or the first provider call (`P3-16`, `src.readiness`).
    try:
        from src.readiness import check_readiness as _ready
        _report = await asyncio.to_thread(_ready, auth_manager)
        for _name in ("accounts", "secrets"):
            _c = (_report.get("checks") or {}).get(_name) or {}
            if _c and not _c.get("ok"):
                logger.critical("Startup check '%s' failed: %s", _name, _c.get("error"))
    except Exception as e:
        logger.warning(f"Startup readiness check skipped: {e}")
    # Wipe any leftover incognito sessions from previous process — they're
    # ephemeral by design and must not survive a restart.
    # `B2459`: on a shared database another copy may be serving a Nobody chat
    # right now, so a copy starting up wipes only on SQLite, where it is the
    # only one.
    try:
        from src import leader as _leader_here
        if not _leader_here.alone():
            raise RuntimeError("a shared database: other copies may hold live Nobody chats")
        from core.database import SessionLocal as _SL, Session as _DbSess
        _db = _SL()
        try:
            # `B2097`: by `nobody_mode`'s names, and with everything a Nobody
            # chat left (`forget_session`), not only its messages.
            from src import nobody_mode as _nobody
            _ghosts = _db.query(_DbSess).filter(_DbSess.name.in_(_nobody.NOBODY_SESSION_NAMES)).all()
            for _g in _ghosts:
                _nobody.forget_session(_db, _g.id)
                _db.delete(_g)
            if _ghosts:
                _db.commit()
                logger.info(f"Purged {len(_ghosts)} leftover incognito session(s)")
        finally:
            _db.close()
    except Exception as e:
        logger.debug(f"Incognito purge skipped: {e}")
    # `B2500`. A step the last stop cut off is closed, and its chat told, before
    # any turn can open a new one. With more than one copy, by the one holding
    # the duties lease and for the copies that have stopped: a step open now
    # may be running on another.
    try:
        from src import leader as _leader_of_steps
        from src import step_ledger as _step_ledger
        if _leader_of_steps.alone():
            await asyncio.to_thread(_step_ledger.sweep_interrupted)
    except Exception as e:
        logger.warning(f"Cut-off step sweep skipped: {e}")
    # `B2503`. A browser a crash left running is stopped before any is opened.
    try:
        from src.browser_leftovers import stop_left_behind as _stop_left_behind
        await asyncio.to_thread(_stop_left_behind)
    except Exception as e:
        logger.warning(f"Left-behind browser sweep skipped: {e}")
    # Strong refs to fire-and-forget startup tasks. Without this, Python may
    # GC tasks created with `asyncio.create_task(...)` before they finish.
    _startup_tasks: list[asyncio.Task] = getattr(app.state, "_startup_tasks", [])
    app.state._startup_tasks = _startup_tasks

    # `B2459`. The work only one copy of Pantheon may run. On SQLite there is
    # one copy and each duty starts here as it always has; on a shared database
    # (more than one copy) it starts on whichever copy holds the duties lease,
    # when it takes it (`src/leader.py`).
    from src import leader as _leader

    def _as_leader(duty):
        _startup_tasks.append(asyncio.create_task(_leader.run_as_leader(duty)))
    if not _leader.alone():
        from src.step_ledger import sweep_loop as _cut_off_step_sweep_loop
        _as_leader(_cut_off_step_sweep_loop)
    # `B2569`. The line between copies: which chat holds which file, who has a
    # Code file open, and an agent's tool asking the copy keeping the live
    # documents to hold them (`src/bus.py`). Nothing to say on SQLite.
    try:
        from src import bus as _bus
        from src import code_claims as _claims
        from src import code_live as _live
        _bus.start()
        if _bus.shared():
            _startup_tasks.append(asyncio.create_task(_claims.keep_telling()))
            _startup_tasks.append(asyncio.create_task(_live.keep_telling()))
    except Exception as _e:
        logger.warning("The line to the other copies of Pantheon did not start: %s", _e)
    if upload_cleanup_func:
        upload_cleanup_task = asyncio.create_task(upload_cleanup_func())
    # Always-on monitor that auto-continues the agent when a background bash
    # job (#!bg) finishes — re-invokes the turn with the job output.
    try:
        from src.bg_monitor import start_bg_monitor
        _startup_tasks.append(start_bg_monitor())
    except Exception as _e:
        logger.warning("Failed to start background-job monitor: %s", _e)
    # Every account's own workspace (its workstation home), made for those
    # that don't have one yet, beside startup rather than ahead of it (the
    # owner, 2026-11-25: workspaces "predefined and assigned on account
    # creation"; accounts made before that get theirs here).
    try:
        from src.workstation_access import provision_all as _provision_all
        _as_leader(lambda: _provision_all(auth_manager))
    except Exception as _e:
        logger.warning("Could not start making every account's workspace: %s", _e)
    # MCP servers can be slow or blocked by local tooling. Connect them after
    # the web server is accepting traffic instead of delaying the whole UI.
    async def _startup_mcp_connections():
        try:
            from src.builtin_mcp import register_builtin_servers
            await register_builtin_servers(mcp_manager)
        except BaseException as e:
            logger.warning(f"Built-in MCP registration failed (non-critical): {type(e).__name__}: {e}")
        try:
            await mcp_manager.connect_all_enabled()
        except asyncio.TimeoutError:
            logger.warning("User MCP startup timed out (non-critical)")
        except BaseException as e:
            logger.warning(f"MCP startup failed (non-critical): {type(e).__name__}: {e}")

    _startup_tasks.append(asyncio.create_task(_startup_mcp_connections()))

    # `B1478`. A `docker compose up -d` (a redeploy, a reboot) starts every
    # service in the project, the backend the admin switched away from too.
    # Where Pantheon has the host's Docker and both local backends are here, put
    # the admin's choice back: the other one stopped. Nothing otherwise.
    async def _hold_workstation_backend():
        try:
            from src import workstation_control as wctl
            from src import workstation_client as _wc
            if not (wctl.available() and _wc.vm_configured()):
                return
            await asyncio.sleep(30)   # let the VM host answer `auto`'s question
            result = await asyncio.to_thread(wctl.hold, _wc.effective_backend())
            if result.get("steps"):
                logger.info("workstation backend held at %s: %s", result.get("backend"),
                            ", ".join(result["steps"]))
        except Exception as e:  # noqa: BLE001 — never a reason not to start
            logger.warning("Holding the workstation backend failed (non-critical): %s", e)

    _as_leader(_hold_workstation_backend)

    # `B1639`. The Knowledge index refills itself as memories, chat search and
    # the tool index do: when it comes back empty (a lost ChromaDB volume),
    # every listed folder is read into it again, on its own thread and behind
    # the embedder's download gate (`personal_docs.start_refill`).
    async def _refill_knowledge():
        try:
            from src.personal_docs import start_refill
            start_refill(personal_docs_mgr)
        except Exception as e:  # noqa: BLE001 — each folder can still be added again by hand
            logger.warning("The Knowledge index refill did not start: %s", e)

    if _leader.alone():
        await _refill_knowledge()
    else:
        _as_leader(_refill_knowledge)

    # `P9-15c`. Chat search by meaning: the index builds its embedding lanes,
    # catches up on old chats and embeds each new message on its own worker
    # thread, so starting it costs this function nothing. With no embedding
    # model set up it stays off and the search says so.
    try:
        from src.chat_vector import chat_index
        chat_index().start()
    except Exception as e:  # noqa: BLE001 — search by keyword still works
        logger.warning("Chat search by meaning not started: %s", e)

    # Startup warmups are opt-in. They make later requests a little warmer, but
    # they also compete with the first seconds of real UI use on slow or busy
    # machines. Default to clear/idle startup and let requests warm what they use.
    _startup_warmups_enabled = env_flag("PANTHEON_STARTUP_WARMUPS", False)
    if _startup_warmups_enabled:
        async def _warmup_tool_index():
            try:
                from src.tool_index import get_tool_index
                idx = await asyncio.to_thread(get_tool_index)
                if idx:
                    await asyncio.to_thread(idx.get_tools_for_query, "warmup", 8)
                    logger.info("[startup] Tool index pre-warmed")
            except Exception as e:
                logger.warning(f"Tool index warmup failed (non-critical): {type(e).__name__}: {e}")

        _startup_tasks.append(asyncio.create_task(_warmup_tool_index()))

        async def _warmup_endpoints():
            try:
                import httpx
                urls = (
                    await asyncio.to_thread(model_discovery.warmup_ping_urls)
                    if model_discovery else []
                )
                from src import paced_http
                for url in urls:
                    try:
                        async with httpx.AsyncClient(
                                timeout=5.0, mounts=paced_http.direct_mounts(url)) as client:
                            await client.get(url)
                        logger.info(f"Warmup ping OK: {url}")
                    except Exception as e:
                        logger.debug(f"Warmup ping failed for endpoint: {e}")
            except Exception as e:
                logger.debug(f"Warmup ping skipped: {e}")

        _startup_tasks.append(asyncio.create_task(_warmup_endpoints()))
    else:
        logger.info("Startup warmups disabled (set PANTHEON_STARTUP_WARMUPS=1 to enable)")

    # Keep-alive is opt-in. The ping path performs model discovery, and when
    # stale LAN endpoints are configured it can add periodic backend pressure
    # that delays unrelated UI requests such as Notes/Documents.
    _keepalive_enabled = env_flag("PANTHEON_MODEL_KEEPALIVE", False)
    if _keepalive_enabled:
        async def _keepalive_loop():
            # `P15-10` — jittered. This one pings every configured endpoint,
            # so an exact sixty seconds means every install with the same
            # provider knocks in the same instant.
            from src.jitter import sleep_jittered
            while True:
                try:
                    await sleep_jittered(60)
                    await _warmup_endpoints()
                except Exception as e:
                    logger.warning(f"Keepalive loop error: {e}")
                    # Back off on error — and jittered especially here, because
                    # a provider outage fails every install at once and an exact
                    # backoff brings them all back together.
                    await sleep_jittered(300)

        _startup_tasks.append(asyncio.create_task(_keepalive_loop()))

    async def _ensure_default_tasks():
        # Create/reconcile default automation tasks + personal assistant for every user.
        owners = set()
        try:
            import json as _json
            auth_path = AUTH_FILE
            with open(auth_path, encoding="utf-8") as f:
                users = _json.load(f).get("users", {})
            owners.update(users.keys())
        except Exception as e:
            logger.debug(f"Default task auth-owner scan: {e}")

        # Also reconcile owners already present in scheduled_tasks. This cleans
        # up stale/demo/deleted-user built-ins that are no longer in auth.json;
        # otherwise their old scheduled rows can keep firing forever.
        try:
            from core.database import SessionLocal, ScheduledTask
            from src.task_scheduler import HOUSEKEEPING_DEFAULTS
            builtin_names = []
            for defs in HOUSEKEEPING_DEFAULTS.values():
                builtin_names.append(defs["name"])
                builtin_names.extend(defs.get("legacy_names") or [])
            db_seed = SessionLocal()
            try:
                rows = db_seed.query(ScheduledTask.owner).filter(
                    (ScheduledTask.action.in_(list(HOUSEKEEPING_DEFAULTS.keys())))
                    | (ScheduledTask.name.in_(builtin_names))
                ).distinct().all()
                owners.update(row[0] for row in rows if row[0])
            finally:
                db_seed.close()
        except Exception as e:
            logger.debug(f"Default task existing-owner scan: {e}")

        try:
            for uname in sorted(owners):
                try:
                    await task_scheduler.ensure_defaults(uname)
                except Exception as e:
                    logger.debug(f"ensure_defaults({uname}): {e}")
        except Exception as e:
            logger.debug(f"Default tasks: {e}")

    # `B2459`. The scheduled work, in the order it always ran: built-in tasks
    # reconciled, skill files given owners, then the task runner and the email
    # pollers. One duty, so on a shared database the copy that takes the lease
    # runs all of it, in this order.
    async def _scheduled_work():
        # Reconcile built-in tasks before the runner starts. Otherwise legacy
        # scheduled built-ins can fire once before being converted to event tasks.
        await _ensure_default_tasks()

        # Disk-backed skills are not covered by the DB legacy-owner sweep. Repair
        # ownerless or deleted/test-owner SKILL.md files so strict owner filtering
        # does not make an existing library look empty after auth/account changes.
        try:
            import json as _json
            auth_path = AUTH_FILE
            with open(auth_path, encoding="utf-8") as f:
                users = _json.load(f).get("users", {})
            primary_owner = None
            for uname, udata in users.items():
                if udata.get("is_admin") is True:
                    primary_owner = uname
                    break
            if not primary_owner and users:
                primary_owner = next(iter(users))
            if primary_owner:
                changed = skills_manager.backfill_owner(primary_owner, set(users.keys()))
                if changed:
                    logger.info("Assigned %s legacy skill file(s) to %s", changed, primary_owner)
        except Exception as e:
            logger.debug(f"Skill owner backfill skipped: {e}")

        # Start scheduled task runner — skip when running under a cron-driven
        # deployment where an external worker drives task firing. Mirrors
        # `PANTHEON_INPROCESS_POLLERS` from the email pollers.
        # `B91`. Was an inline off-list that read a bare `PANTHEON_INPROCESS_TASKS=`
        # as *off*; blank now means unset, which is the rule `settings.env_backed`
        # already established for the string half of this question.
        if env_flag("PANTHEON_INPROCESS_TASKS", True):
            await task_scheduler.start()
        else:
            logger.info(
                "In-process task scheduler disabled (PANTHEON_INPROCESS_TASKS=0); "
                "drive task firing externally (e.g. cron)."
            )
        # `B1137`. The email pollers — the scheduled-mail sender and the background
        # inbox check — start here, where a loop is running. `setup_email_routes`
        # starts them at import only when the import itself ran inside a loop
        # (`uvicorn app:app`); otherwise their start waited for the first inbox
        # listing. Idempotent, and it honours `PANTHEON_INPROCESS_POLLERS`.
        try:
            from routes.email_pollers import _start_poller as _start_email_pollers
            _start_email_pollers()
        except Exception as e:
            logger.warning("Email pollers did not start: %s", e)

    if _leader.alone():
        await _scheduled_work()
    else:
        _as_leader(_scheduled_work)
    # Periodic null-owner sweep — re-runs the legacy-owner assignment hourly
    # so any data created while auth was disabled / localhost-bypassed gets
    # claimed by the admin instead of staying world-visible (M19).
    async def _null_owner_sweep_loop():
        # `P15-10` — jittered. This one is local-only, so it is not part of the
        # cross-install herd; it is spread anyway because "every recurring job"
        # is a rule worth being able to check mechanically, and an exception
        # that has to be argued each time is an exception nobody checks.
        from src.jitter import sleep_jittered
        while True:
            try:
                await sleep_jittered(3600)
                from core.database import _migrate_assign_legacy_owner
                await asyncio.to_thread(_migrate_assign_legacy_owner)
            except Exception as e:
                logger.debug(f"Null-owner sweep skipped: {e}")
                await sleep_jittered(3600)

    _as_leader(_null_owner_sweep_loop)

    # `B2465`. Pantheon Boards' pulse: Apollo triages new Inbox cards, starts
    # Ready cards on boards set to Auto, and flags a stalled card Stuck. One
    # copy runs it (the duties lease); a new or moved card nudges it at once.
    from src.boards.pulse import pulse_loop as _board_pulse_loop
    _as_leader(lambda: _board_pulse_loop(auth_manager))

    # `B2598`. Every enabled telemetry source's alerts, read every 30 seconds;
    # a change fires `telemetry_alert` and may open an Apollo goal. One copy
    # runs it (the duties lease), or every copy would fire each alert.
    from src.telemetry_alerts import watch_loop as _telemetry_alert_watch_loop
    _as_leader(lambda: _telemetry_alert_watch_loop(auth_manager))

    # `B2747`. The audit trails, sent on to every destination an admin gave;
    # nothing where none is. One copy runs it (the duties lease), so rows go
    # in order and once.
    from src.audit_forward import forward_loop as _audit_forward_loop
    _as_leader(_audit_forward_loop)

    # `B2667`. The listener a host's outbound runner dials, when
    # PANTHEON_RUNNER_PORT names a port; every copy listens, and the queue is
    # the database's, so a question asked of any copy reaches the runner.
    try:
        from src import host_runner as _host_runner
        await _host_runner.start()
    except Exception:  # noqa: BLE001 — a host-access listener never stops a start
        logger.warning("Host access: the runner listener did not start", exc_info=True)
    # `B2681`. Autopilot's clock: windows end on time, and each sends its
    # daily digest. Every copy ticks; only the duties lease's holder acts.
    try:
        from src import host_autopilot as _host_autopilot
        _host_autopilot.start()
    except Exception:  # noqa: BLE001
        logger.warning("Host access: Autopilot's clock did not start", exc_info=True)

    # `B2621`. The device lists and credentials the store's collectors read,
    # written before the collectors start (compose waits on this app being
    # healthy), so each finds its file; empty until an admin adds a device.
    try:
        from src.telemetry_targets import write_files as _write_telemetry_targets
        _ok, _problem = await asyncio.to_thread(_write_telemetry_targets)
        if not _ok:
            logger.warning("Telemetry: %s", _problem)
    except Exception:  # noqa: BLE001 — telemetry never stops a start
        logger.warning("Telemetry: the device lists were not written", exc_info=True)

    # `B2555`. A notification held through someone's quiet hours goes out when
    # they end; old read ones are cleared. One copy runs it.
    from src.notifications import delivery_loop as _notification_delivery_loop
    _as_leader(_notification_delivery_loop)

    # `B3010`. A message on its way to a busy Apollo waits in this process; one
    # that a restart cut off is marked so, and said. One copy runs it.
    async def _passbacks_cut_off():
        from src.apollo.passback import recover
        try:
            await asyncio.to_thread(recover)
        except Exception:  # noqa: BLE001 — never stops a start
            logger.warning("Messages on their way to Apollo were not looked over", exc_info=True)
    _as_leader(_passbacks_cut_off)

    # `B560`. An unanswered approval is denied at its deadline, not whenever
    # the store is next touched: on an idle box nothing else would reach
    # `_purge_expired_locked`. Jittered, a few seconds apart.
    from src.tool_approvals import approval_sweep_loop
    _startup_tasks.append(asyncio.create_task(approval_sweep_loop()))
    # `B2796`. A change on a console that a crash cut off is taken back. One copy
    # runs it: two typing on one console would be neither's session.
    from src.infra_plan import recover_loop as _console_recover_loop
    _as_leader(_console_recover_loop)
    # `B3062`. A job on a host that a restart left without anybody waiting for it is found
    # again, and its plan goes on. One copy runs it.
    from src.host_jobs import follow_loop as _host_jobs_follow_loop
    _as_leader(_host_jobs_follow_loop)
    # `B2788`. Zones the person checked once are tried again, and they are told
    # when one stops being kept the way they drew it.
    from src.zones import watch_loop as _zone_watch_loop
    _as_leader(_zone_watch_loop)
    # `B2916`: a nightly copy of each switch's configuration, where a person set that up.
    from src.config_copies import night_loop as _config_copies_loop
    _as_leader(_config_copies_loop)

    # Nightly skill audit — at ~02:00 local, test + judge a batch of the
    # least-recently-checked skills, auto-fixing/escalating weak ones (never
    # deletes). Rotates through the library so each night covers different
    # skills. Gated by the `skill_audit_nightly` setting (default on); hour via
    # `skill_audit_hour` (default 2), batch size via `skill_audit_batch` (8).
    async def _skill_audit_nightly_loop():
        # `P15-10` — the worked example of why this matters. A nightly job at
        # exactly 02:00 is the single worst time to pick, because it is the time
        # everyone picks, and it is the job whose spike lands when nobody is
        # awake to see it. Spread across the five minutes after the hour.
        from src.jitter import next_daily_run
        from routes.skills_routes import scheduled_audit_hour
        while True:
            hour = scheduled_audit_hour()
            # `B1462`: wake at least every 15 minutes to re-read the hour, so a
            # change takes effect for the next run rather than the one after.
            target = time.monotonic() + max(60, next_daily_run(hour))
            moved = False
            while (left := target - time.monotonic()) > 0:
                await asyncio.sleep(min(left, 900))
                if scheduled_audit_hour() != hour:
                    moved = True
                    break
            if moved:
                continue
            try:
                from src.settings import get_setting
                if not get_setting("skill_audit_nightly", True):
                    continue
                batch = int(get_setting("skill_audit_batch", 8) or 8)
                from routes.skills_routes import run_scheduled_skill_audit
                await run_scheduled_skill_audit(skills_manager, owner=None, max_skills=batch)
            except Exception as e:
                logger.warning(f"Nightly skill audit failed: {e}")

    _as_leader(_skill_audit_nightly_loop)

    # `B2425`. Strict label keys: checked now and every hour. A key that went
    # missing, or is not the one its data was sealed with, locks its label
    # (listed, never deleted) until it is back.
    async def _label_key_health_loop():
        from src import label_key_health
        from src.jitter import sleep_jittered
        while True:
            try:
                await asyncio.to_thread(label_key_health.check)
            except Exception as e:  # noqa: BLE001
                logger.warning("Label key health check failed: %s", type(e).__name__)
            await sleep_jittered(label_key_health.CHECK_EVERY_SECONDS)

    _as_leader(_label_key_health_loop)

    # `B2423`. Labeled chats past their label set's purge window and hold are
    # deleted once a night (their keys shredded); a set whose key is locked
    # waits. Hour via `label_retention_hour` (default 3).
    async def _label_retention_nightly_loop():
        from src.jitter import next_daily_run
        from src.settings import get_setting
        while True:
            try:
                raw = get_setting("label_retention_hour", 3)
                hour = int(raw) if raw not in (None, "") else 3
                if not 0 <= hour <= 23:
                    hour = 3
            except (TypeError, ValueError):
                hour = 3
            await asyncio.sleep(max(60, next_daily_run(hour)))
            try:
                from src import label_retention
                await asyncio.to_thread(label_retention.run, session_manager)
            except Exception as e:  # noqa: BLE001
                logger.warning("Label retention run failed: %s", type(e).__name__)
            # `B2427`. Then each compartment is backed up apart from the main
            # backup, and the audit chain's head is copied into every one.
            try:
                from core import label_stores
                from core.database import engine as _main_engine
                await asyncio.to_thread(label_stores.nightly, _main_engine)
            except Exception as e:  # noqa: BLE001
                logger.warning("Compartment backup run failed: %s", type(e).__name__)

    # `B2427`. Rows a move or delete left in a compartment when it stopped
    # between its two commits are swept once at startup, before any chat opens.
    async def _label_compartment_sweep():
        try:
            from core import label_stores
            from core.database import engine as _main_engine
            n = await asyncio.to_thread(label_stores.sweep_strays, _main_engine)
            if n:
                logger.info("Swept %d stray compartment chat(s)", n)
        except Exception as e:  # noqa: BLE001
            logger.warning("Compartment sweep failed: %s", type(e).__name__)

    _as_leader(_label_compartment_sweep)
    _as_leader(_label_retention_nightly_loop)

    # Forge serve lifecycle — kills scheduler-launched serves whose
    # window-end has passed. Paired with the cookbook_serve builtin
    # action; both are no-ops unless a scheduled task actually launches
    # something with end_after_min set. Removing this line + the
    # cookbook_serve entry in BUILTIN_ACTIONS + src/cookbook_serve_lifecycle.py
    # removes the feature.
    from src.cookbook_serve_lifecycle import cookbook_serve_lifecycle_loop
    _as_leader(cookbook_serve_lifecycle_loop)

    # OTLP metrics push (`P16-19`) — the push half of `P16-12`, for a Pantheon
    # a collector cannot scrape into. The loop is unconditional and the WORK is
    # not: it wakes, reads `otlp_endpoint`, and goes back to sleep unless the
    # operator has set one. Gating the task on a setting read at startup would
    # mean turning the exporter on needed a restart, and the shipped state is
    # off, so that is the state that must be cheap to leave.
    from src.otlp_export import push_loop as _otlp_push_loop
    _startup_tasks.append(asyncio.create_task(_otlp_push_loop()))

    # `B1581`: the route tables, built here rather than by the first request
    # that walks past them — see `build_routes`.
    try:
        from src.app_helpers import build_routes
        logger.info("Built %d routers' routes", build_routes(app))
    except Exception as e:
        logger.warning("Routes not built ahead of the first request: %s", e)

    logger.info("Application startup complete")

async def _shutdown_event():
    logger.info("Application shutting down...")
    # `B3062`. A plan that waits for a job on a host is cut off by this, not stopped.
    from src import host_jobs as _host_jobs
    _host_jobs.leave()
    # `B2944`: the replies still being written, before anything they lean on
    # (the scheduler, the tools' servers) is taken away.
    try:
        from src import agent_runs as _agent_runs
        await _agent_runs.wind_down()
    except Exception as e:
        logger.warning(f"Error saving the replies in progress: {e}")
    if upload_cleanup_task:
        upload_cleanup_task.cancel()
        try:
            await upload_cleanup_task
        except asyncio.CancelledError:
            pass
    # Stop task scheduler (no-op if it never started under the gate)
    try:
        await task_scheduler.stop()
    except Exception as e:
        logger.warning(f"Error stopping the task scheduler: {e}")
    # `B2459`: give the duties lease up, so the next copy takes it at once.
    # After the runs here have ended: the copy that takes it goes on with them.
    try:
        from src import leader as _leader
        await _leader.stop()
    except Exception as e:
        logger.warning(f"Error giving up the duties lease: {e}")
    # `B2667`: stop the runner listener and its TLS process
    try:
        from src import host_runner as _host_runner
        await _host_runner.stop()
        from src import host_autopilot as _host_autopilot
        await _host_autopilot.stop()
    except Exception as e:
        logger.warning(f"Error stopping the runner listener: {e}")
    # `B2569`: close the line to the other copies
    try:
        from src import bus as _bus
        _bus.stop()
    except Exception as e:
        logger.warning(f"Error closing the line to the other copies: {e}")
    # Close webhook manager
    try:
        await webhook_manager.close()
    except Exception as e:
        logger.warning(f"Webhook manager shutdown error: {e}")
    # `B2439`: close the kept connections to the workstation daemons
    try:
        from src.workstation_client import close_shared
        await close_shared()
    except Exception as e:
        logger.warning(f"Workstation pool shutdown error: {e}")
    # Disconnect all MCP servers
    try:
        await mcp_manager.disconnect_all()
    except Exception as e:
        logger.warning(f"MCP shutdown error: {e}")
    # `B2503`. Pantheon's own browsers stop with it, not only at `atexit`.
    try:
        from src.local_browser import stop_started as _stop_browsers
        await asyncio.to_thread(_stop_browsers)
    except Exception as e:
        logger.warning(f"Browser shutdown error: {e}")
    logger.info("Application shutdown complete")


#: `B1595`. How long a stopping server waits for the connections it holds
#: before it closes them. With no bound, uvicorn waits for every connection to
#: close on its own: a client that keeps a keep-alive connection busy — one the
#: server accepted at the moment it was told to stop, so its sweep of open
#: connections missed it — kept a SIGTERM'd server answering for as long as the
#: client kept asking (measured: 300 answers over 84 s, then the test gave up),
#: and a request whose body never finishes holds it until the 45 s request
#: ceiling. Docker's own stop allows ten seconds before SIGKILL; this is the
#: same allowance for the native install, after which the server stops.
GRACEFUL_SHUTDOWN_SECONDS = 10


if __name__ == "__main__":
    import uvicorn

    bind_host = os.getenv("APP_BIND", "127.0.0.1")
    bind_port = int(os.getenv("APP_PORT", "7000"))

    uvicorn.run(app, host=bind_host, port=bind_port, log_level="info",
                timeout_graceful_shutdown=GRACEFUL_SHUTDOWN_SECONDS)
