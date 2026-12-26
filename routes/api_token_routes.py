# SPDX-License-Identifier: AGPL-3.0-or-later
"""API Token management routes — /api/tokens/*."""

import asyncio

from fastapi import APIRouter, HTTPException, Request, Form

from core.api_tokens import (
    TOKEN_DAY_CHOICES, TOKEN_DAYS, TOKEN_PREFIX_LEN, expiry_for, is_expired, longest_token_days, mint_token,
)
from core.database import get_db_session, ApiToken
from core.middleware import require_admin
from src import audit_context
from src.auth_helpers import get_current_user

MAX_NAME_LEN = 100
DEFAULT_SCOPES = "chat"
ALLOWED_SCOPES = {
    "chat",
    "todos:read",
    "todos:write",
    "documents:read",
    "documents:write",
    "email:read",
    "email:draft",
    "email:send",
    "calendar:read",
    "calendar:write",
    "memory:read",
    "memory:write",
    "cookbook:read",
    "cookbook:launch",
    # P16-12. Read-only, and narrower than it looks: it grants the aggregate
    # scrape body and nothing else — no message content, no settings, no
    # per-session detail. A Prometheus scrape config wants exactly one
    # credential with exactly one power, and giving it `chat` would be handing
    # a monitoring system the ability to talk to the model.
    "metrics:read",
    # `B2597`. The other direction, and just as narrow: push telemetry into
    # the bundled Prometheus (`POST /api/v1/write`, `POST /v1/metrics`) and
    # nothing else — it cannot read a single series back, nor reach the model.
    # One token per sender, so revoking a box is one delete.
    "metrics:write",
    # `B2598`. Hand alerts in (`POST /api/telemetry/alerts/incoming`, the
    # Alertmanager webhook body, which Grafana's contact point sends too) and
    # nothing else.
    "alerts:write",
    # `code-ide` P20 (`B2434`). The Code page's MCP server (`/api/mcp/code`):
    # read is the person's projects, files, review list, problems and tests;
    # write adds edits (each waiting for review), commands and settling a review.
    "code:read",
    "code:write",
}
TOKEN_PROFILES = {
    "chat": ["chat"],
    "metrics": ["metrics:read"],
    "telemetry_sender": ["metrics:write"],   # `B2597`
    "alert_sender": ["alerts:write"],        # `B2598`
    "codex_todos": ["todos:read", "todos:write"],
    "codex_documents": ["documents:read", "documents:write"],
    "codex_email_drafts": ["email:read", "email:draft", "documents:read", "documents:write"],
    # `code-ide` P20: an MCP client driving the Code page (LM Studio, Claude
    # Desktop, Cursor…), `docs/mcp-code.md`.
    "code_ide": ["code:read", "code:write"],
}


def _normalize_scopes(scopes: str | list[str] | None = None, profile: str | None = None) -> list[str]:
    profile = profile if isinstance(profile, str) else None
    profile_key = (profile or "").strip()
    if profile_key:
        if profile_key not in TOKEN_PROFILES:
            raise HTTPException(400, "Unknown token profile")
        requested = list(TOKEN_PROFILES[profile_key])
    elif isinstance(scopes, list):
        requested = [str(s).strip() for s in scopes if str(s).strip()]
    elif isinstance(scopes, str) and scopes:
        requested = [s.strip() for s in scopes.replace(" ", ",").split(",") if s.strip()]
    else:
        requested = [DEFAULT_SCOPES]

    normalized = []
    for scope in requested:
        if scope not in ALLOWED_SCOPES:
            raise HTTPException(400, f"Unknown token scope: {scope}")
        if scope not in normalized:
            normalized.append(scope)

    def ensure_before(write_scope: str, read_scope: str):
        if write_scope not in normalized or read_scope in normalized:
            return
        idx = normalized.index(write_scope)
        normalized.insert(idx, read_scope)

    ensure_before("todos:write", "todos:read")
    ensure_before("documents:write", "documents:read")
    ensure_before("calendar:write", "calendar:read")
    ensure_before("memory:write", "memory:read")
    ensure_before("email:draft", "email:read")
    ensure_before("cookbook:launch", "cookbook:read")
    ensure_before("code:write", "code:read")

    return normalized or [DEFAULT_SCOPES]


def _ends(expires_at) -> dict:
    """`B2741`. A token's end date, as every answer here gives it (naive UTC,
    as `last_used_at` is; the page appends the Z)."""
    return {"expires_at": expires_at.isoformat() if expires_at else None,
            "expired": is_expired(expires_at)}


def _expiry(days) -> object:
    try:
        return expiry_for(days)
    except ValueError as e:
        raise HTTPException(400, str(e))


def setup_api_token_routes() -> APIRouter:
    router = APIRouter(prefix="/api", tags=["api_tokens"])

    @router.get("/tokens")
    def list_tokens(request: Request):
        require_admin(request)
        with get_db_session() as db:
            tokens = db.query(ApiToken).all()
            return [
                {
                    "id": t.id,
                    "name": t.name,
                    "owner": getattr(t, "owner", None),
                    "token_prefix": t.token_prefix,
                    "scopes": [s.strip() for s in (getattr(t, "scopes", "") or DEFAULT_SCOPES).split(",") if s.strip()],
                    "is_active": t.is_active,
                    "last_used_at": t.last_used_at.isoformat() if t.last_used_at else None,
                    "created_at": t.created_at.isoformat() if t.created_at else None,
                    **_ends(getattr(t, "expires_at", None)),
                }
                for t in tokens
            ]

    def _invalidate_cache(request: Request):
        """Tell the auth middleware its cached token map is stale."""
        try:
            invalidator = getattr(request.app.state, "invalidate_token_cache", None)
            if invalidator:
                invalidator()
        except Exception:
            pass

    @router.get("/tokens/profiles")
    def token_profiles(request: Request):
        require_admin(request)
        return {
            "profiles": TOKEN_PROFILES,
            "allowed_scopes": sorted(ALLOWED_SCOPES),
            # `B2741`: how long a token may last, for the form's own menu.
            "days": {"choices": list(TOKEN_DAY_CHOICES), "default": TOKEN_DAYS,
                     "longest": longest_token_days()},
        }

    @router.post("/tokens")
    def create_token(
        request: Request,
        name: str = Form(""),
        scopes: str = Form(None),
        profile: str = Form(None),
        expires_in_days: int = Form(None),
    ):
        require_admin(request)
        name = name.strip()[:MAX_NAME_LEN]
        if not name:
            raise HTTPException(400, "Token name is required")
        owner = get_current_user(request)
        scope_list = _normalize_scopes(scopes, profile)
        scopes_value = ",".join(scope_list)

        # Called as a function by tests, an unsent field is FastAPI's marker.
        days = expires_in_days if isinstance(expires_in_days, int) else None
        if days is not None:
            _expiry(days)   # a number that isn't one is refused in words
        with get_db_session() as db:
            row, raw_token = mint_token(db, owner=owner, name=name, scopes=scopes_value, days=days)
            token_id, ends = row.id, _ends(row.expires_at)
        _invalidate_cache(request)
        audit_context.about(token_id=token_id, scopes=scopes_value)   # `B2745`

        return {
            "id": token_id,
            "name": name,
            "owner": owner,
            "token": raw_token,
            "token_prefix": raw_token[:TOKEN_PREFIX_LEN],
            "scopes": scope_list,
            **ends,
        }

    @router.patch("/tokens/{token_id}")
    async def update_token(request: Request, token_id: str):
        require_admin(request)
        current_user = get_current_user(request)
        try:
            payload = await request.json()
        except Exception:
            payload = {}
        if not isinstance(payload, dict):
            payload = {}

        def _db_work():
            with get_db_session() as db:
                token = db.query(ApiToken).filter(ApiToken.id == token_id).first()
                if not token:
                    raise HTTPException(404, "Token not found")
                if current_user and token.owner != current_user:
                    raise HTTPException(403, "Not your token")
                if isinstance(payload.get("name"), str) and payload["name"].strip():
                    token.name = payload["name"].strip()[:MAX_NAME_LEN]
                # Only touch scopes when the caller actually sent them. A partial
                # update such as a rename ({"name": ...} with no "scopes" key) must
                # not silently reset the token to the default scope — that dropped
                # every previously granted scope.
                if "scopes" in payload:
                    token.scopes = ",".join(_normalize_scopes(payload.get("scopes")))
                # `B2741`: counted from now, so a lapsed one works again.
                if payload.get("expires_in_days") is not None:
                    token.expires_at = _expiry(payload["expires_in_days"])
                db.add(token)
                current_scopes = [
                    s.strip()
                    for s in (getattr(token, "scopes", "") or DEFAULT_SCOPES).split(",")
                    if s.strip()
                ]
                response = {
                    "id": token_id,
                    "name": getattr(token, "name", ""),
                    "owner": getattr(token, "owner", None),
                    "token_prefix": getattr(token, "token_prefix", ""),
                    "scopes": current_scopes,
                    **_ends(getattr(token, "expires_at", None)),
                }
            return response
        # `B1223`: the token's row is read and written off the event loop.
        response = await asyncio.to_thread(_db_work)
        _invalidate_cache(request)
        return response

    @router.delete("/tokens/{token_id}")
    def delete_token(request: Request, token_id: str):
        require_admin(request)
        current_user = get_current_user(request)
        with get_db_session() as db:
            token = db.query(ApiToken).filter(ApiToken.id == token_id).first()
            if not token:
                raise HTTPException(404, "Token not found")
            if current_user and token.owner != current_user:
                raise HTTPException(403, "Not your token")
            db.delete(token)
        _invalidate_cache(request)
        return {"status": "deleted"}

    return router
