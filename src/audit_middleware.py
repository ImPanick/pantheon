# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every change behind an admin gate leaves a row, whichever route it is
(`B2745`).

The admin audit is written here and not by each route, because a list of
routes to remember is a list somebody forgets. `require_admin` and
`require_operator` mark the request they were asked about
(`audit_context.note_gate`); when the handler is done, a request that changes
something and stood behind a gate is one `admin_audit` row: who, the method and
the route as it is declared, the ids in its path, what was answered, and
whether it came from a browser, an API token or the assistant. One a gate
refused is recorded too. Never its body: a body is where passwords and keys
are.

A handler that recorded the change itself, with more to say (an account made,
a share ended), is not recorded again. A settings save does not count as that:
its row names the keys, this one the request, and both carry the same request
id.

The row is written after the answer has gone out, in a worker thread, so it
neither delays an answer nor can break one. It sits inside `AuthMiddleware`,
which has already said who is asking.
"""
from __future__ import annotations

import asyncio
import logging
import re
import secrets
import uuid
from typing import Any, Dict, List, Optional, Set

from src import audit_context as ac

logger = logging.getLogger(__name__)

CHANGES = frozenset({"POST", "PUT", "PATCH", "DELETE"})

#: Reads worth a row: each hands over everything at once.
READS = {
    "/api/export": "a copy of everything a backup holds",
    "/api/admin/access/audit.csv": "the access audit",
    "/api/admin/audit/trail.csv": "the audit trail",
}

#: Requests that would only add noise, and why. A refused one is still kept.
QUIET = {
    ("POST", "/api/cookbook/state"): "the Forge page saves its own form state as it is typed",
    ("POST", "/api/auth/networks/check"): "checks a network list while it is typed; it saves nothing",
}
#: The same, by how the route ends: a provider's sign-in is polled every few
#: seconds until the person has typed its code.
QUIET_ENDINGS = ("/device/poll",)

_SECRET_PARAM = re.compile(r"(token|secret|password|key)$", re.IGNORECASE)
_MAX_PARAM = 80
_writing: Set[Any] = set()   # kept, so a task nobody waits for any more still runs


def _who(scope: Dict[str, Any]) -> ac.Acting:
    """Who `AuthMiddleware` said is asking, and through what."""
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
    from src.owner_identity import INTERNAL_TOOL_USER
    state = scope.get("state") or {}
    user = state.get("current_user")
    client = scope.get("client")
    ip = client[0] if client else None
    rid = uuid.uuid4().hex[:12]
    if state.get("api_token"):
        return ac.Acting(state.get("api_token_owner"), ac.TOKEN, ip=ip, request_id=rid,
                         token_id=str(state.get("api_token_id") or "") or None)
    wanted = INTERNAL_TOOL_HEADER.lower().encode()
    given = next((v for k, v in scope.get("headers") or [] if k.lower() == wanted), b"")
    if given and secrets.compare_digest(given, INTERNAL_TOOL_TOKEN.encode()):
        return ac.Acting(None if user == INTERNAL_TOOL_USER else user, ac.ASSISTANT,
                         ip=None, request_id=rid)
    return ac.Acting(user, ac.BROWSER if user else ac.SYSTEM, ip=ip, request_id=rid)


def _route(scope: Dict[str, Any]) -> str:
    """The route as declared (`/api/tokens/{token_id}`), so rows about one
    route group together and an id is not mistaken for a new route."""
    from core.middleware import get_application_route_path
    path = get_application_route_path(scope)
    declared = getattr(scope.get("route"), "path", None)
    if isinstance(declared, str) and declared:
        # A route included under a prefix may know only its own part.
        if path.count("/") == declared.count("/") or "{" not in declared:
            if path.startswith(declared.split("{", 1)[0]):
                return declared
    # Longest value first, and whole segments only.
    parts = path.split("/")
    for name, value in (scope.get("path_params") or {}).items():
        text = str(value)
        parts = [f"{{{name}}}" if p == text else p for p in parts]
    return "/".join(parts)[:200]


def _ids(scope: Dict[str, Any]) -> List[str]:
    """`name=value` for each part of the path that is an id, never a secret."""
    return [f"{name}={str(value)[:_MAX_PARAM]}"
            for name, value in (scope.get("path_params") or {}).items()
            if not _SECRET_PARAM.search(name)][:8]


def quiet(method: str, route: str) -> bool:
    return (method, route) in QUIET or route.endswith(QUIET_ENDINGS)


def outcome_of(status: Optional[int]) -> str:
    if status == 403:
        return "refused"
    return "ok" if status is not None and status < 400 else "error"


class AdminAuditMiddleware:
    """Plain ASGI, so a streamed answer passes through as it comes."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        who = _who(scope)
        held = ac.current.set(who)
        status: Dict[str, Optional[int]] = {"code": None}

        async def noting(message):
            if message["type"] == "http.response.start":
                status["code"] = message["status"]
            await send(message)

        try:
            await self.app(scope, receive, noting)
        except Exception:
            status["code"] = status["code"] or 500
            raise
        finally:
            who.over = True
            ac.current.reset(held)
            await self._finish(scope, who, status["code"])

    async def _finish(self, scope, who: ac.Acting, code: Optional[int]) -> None:
        try:
            row = self._row(scope, who, code)
            if row is None and not who.pending:
                return
            # A task of its own, so the row is written though the person has
            # gone and the server is cancelling the rest of the request.
            task = asyncio.create_task(self._write(list(who.pending), row))
            _writing.add(task)
            task.add_done_callback(_writing.discard)
            await asyncio.shield(task)
        except Exception:  # noqa: BLE001 — recording a request never breaks it
            logger.warning("a request behind an admin gate was not recorded", exc_info=True)

    @staticmethod
    async def _write(pending: List[Any], row: Optional[Dict[str, Any]]) -> None:
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if row is not None:
            from src.events import record_admin_audit
            await asyncio.to_thread(record_admin_audit, **row)

    @staticmethod
    def _row(scope, who: ac.Acting, code: Optional[int]) -> Optional[Dict[str, Any]]:
        method = scope["method"].upper()
        if who.gate is None or who.recorded:
            return None
        outcome = outcome_of(code)
        # A gate asked as a question and answered no is not a refusal unless
        # the request was in fact refused.
        if not who.gate_passed and outcome != "refused":
            return None
        route = _route(scope)
        if method not in CHANGES and route not in READS:
            return None
        if outcome != "refused" and quiet(method, route):
            return None
        detail: Dict[str, Any] = {"route": route, "status": code, "gate": who.gate,
                                  "request": who.request_id}
        ids = _ids(scope) + who.about[:8]
        if ids:
            detail["ids"] = ids
        if who.ip:
            detail["ip"] = who.ip
        if who.token_id:
            detail["with"] = who.token_id
        return {"action": f"{method} {route}", "actor": who.actor, "outcome": outcome,
                "via": who.via, "detail": detail}
