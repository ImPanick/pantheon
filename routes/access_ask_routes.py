# SPDX-License-Identifier: AGPL-3.0-or-later
"""A yes to more access, on the card that asks for it. `B3040`.

    POST /api/access/{key}     give what the card asks for (`src/access_asks.py`)

`key` is a waiting card's approval id, or `back:<plan>` for a plan to put back. It
takes a signed-in person's own press, never a token's or a tool's, and only from the
one the card is for, or someone who may answer that fix. What is asked is read from
the server's own copy of the card; a page sends only which login, and their password.

This gives the access and nothing else: the plan runs when its card is answered.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from routes.infra_routes import _as_admin
from routes.person_network_routes import _body, _refused
from routes.vault_mine_routes import WRONG_PASSWORD, _password_ok
from src.auth_helpers import only_a_person_can, request_is_a_person, require_user

ONLY_A_PERSON = only_a_person_can("give Apollo more access")
GONE = "This card is not waiting any more. Ask for it again."


def _asked(key: str, user: str, admin: bool):
    """`(whose run it is, what is asked)` for a person who may answer it, or None."""
    from src import access_asks as Q
    from src import hosts as H
    from src.tool_approvals import _normalized_owner, tool_approval_store
    if key.startswith("back:"):
        got = Q.waiting(key)
        return got if got and got[0].casefold() == user.casefold() else None
    pending = tool_approval_store.peek(key)
    if pending is None or not Q.asks_in(pending.shown):
        return None
    if pending.owner != _normalized_owner(user) and not H.may_answer_fix(pending.shown, pending.owner, user, admin=admin):
        return None
    return pending.owner, Q.asks_in(pending.shown)


def setup_access_ask_routes() -> APIRouter:
    router = APIRouter(prefix="/api/access", tags=["access"])
    going: set = set()

    @router.post("/{key}")
    async def give_access(key: str, request: Request):
        from src import access_asks as Q
        from src.public_origin import public_origin
        user = require_user(request)
        if not request_is_a_person(request):
            return _refused(ONLY_A_PERSON, 403)
        try:
            body = await _body(request)
        except ValueError as e:
            return _refused(str(e))
        admin = _as_admin(request)
        got = await asyncio.to_thread(_asked, key, user, admin)
        if got is None:
            return _refused(GONE, 404)
        owner, asks = got
        if key in going:
            return _refused("It is being set up now. Wait a moment.", 409)
        going.add(key)
        try:
            if any(a["kind"] == "vault" for a in asks) and user.casefold() == owner.casefold():
                if not await _password_ok(request, user, body.get("password")):
                    return _refused(WRONG_PASSWORD, 403)
                await asyncio.to_thread(_unlock, user)
            await Q.give(key, asks, owner=owner, by=user, admin=admin, body=body, origin=public_origin(request))
            if not key.startswith("back:") and await asyncio.to_thread(_asked, key, user, admin) is None:
                Q.ended_without_a_yes(key)      # answered, replaced or run out while it was being set up
                return _refused(GONE, 409)
        except Q.AccessRefused as r:
            return _refused(r.sentence, r.status)
        finally:
            going.discard(key)
        return {"ok": True}

    return router


def _unlock(user: str) -> None:
    from core.database import SessionLocal
    from src import vault as V
    from src.events import record_access_audit
    db = SessionLocal()
    try:
        V.unlock(db, user)
    finally:
        db.close()
    record_access_audit("vault_unlocked", actor=user, subject=user, detail={"how": "on a card that asked for it"})


__all__ = ["setup_access_ask_routes"]
