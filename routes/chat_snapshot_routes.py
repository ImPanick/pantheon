# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2561` · A chat shared as a read-only copy (`src/chat_snapshots.py`).

* ``POST /api/session/{sid}/snapshots``: the chat's owner copies it as it is
  now; the answer is the copy, which the share dialog then shares.
* ``GET /api/chat-snapshots``: the caller's own copies and the ones shared
  with them.
* ``GET /api/chat-snapshots/{id}``: one copy, to its owner or someone it is
  shared with; anyone else gets *not found*.
* ``DELETE /api/chat-snapshots/{id}``: its owner withdraws it.
* ``GET|POST /api/chat-snapshots/{id}/shares`` and
  ``DELETE /api/chat-snapshots/{id}/shares/{share_id}``: who it reaches.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal
from src import chat_snapshots as cs
from src.auth_helpers import effective_user, require_chat_api_token_scope
from src.design_access import AccessRefused

logger = logging.getLogger(__name__)


class ShareBody(BaseModel):
    name: Optional[str] = None
    group: Optional[str] = None
    role: str = "viewer"


def _user(request: Request) -> str:
    user = effective_user(request)
    if not user:
        raise HTTPException(401, "Authentication required")
    return user


def _run(work: Callable[[Any], Any], *, write: bool = False) -> Any:
    db = SessionLocal()
    try:
        out = work(db)
        if write:
            db.commit()
        return out
    except AccessRefused as e:
        db.rollback()
        raise HTTPException(e.status, e.sentence)
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.warning("A shared chat call failed: %s: %s", type(e).__name__, e)
        raise HTTPException(500, "That didn't save. Try again.")
    finally:
        db.close()


def setup_chat_snapshot_routes(session_manager) -> APIRouter:
    # `effective_user` answers a token with its owner, so the scope is asked
    # first, as it is on the chat, session and history routers.
    router = APIRouter(dependencies=[Depends(require_chat_api_token_scope)])

    def _take(user: str, sid: str) -> Dict[str, Any]:
        from core.database import Session as DbSession
        from routes.session_routes import _transcript_entries

        def work(db):
            chat = db.query(DbSession).filter(DbSession.id == sid).first()
            if chat is None or not cs.owns(chat, user):
                raise AccessRefused("Chat not found", 404)
            why = cs.refusal(db, chat)
            if why:
                raise AccessRefused(why, 409)
            try:
                session = session_manager.get_session(sid)
            except KeyError:
                raise AccessRefused("Chat not found", 404)
            snap = cs.take(db, chat, user, list(_transcript_entries(session)))
            return cs.view(db, cs.SnapAccess(snap, "owner", user))
        return _run(work, write=True)

    @router.post("/api/session/{sid}/snapshots")
    async def take_chat_snapshot(sid: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_take, _user(request), sid)

    @router.get("/api/chat-snapshots")
    async def list_chat_snapshots(request: Request) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(_run, lambda db: cs.listing(db, user))

    @router.get("/api/chat-snapshots/{snap_id}")
    async def read_chat_snapshot(snap_id: str, request: Request) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(_run, lambda db: cs.view(db, cs.snapshot_access(db, user, snap_id)))

    @router.delete("/api/chat-snapshots/{snap_id}")
    async def withdraw_chat_snapshot(snap_id: str, request: Request) -> Dict[str, Any]:
        user = _user(request)

        def work(db):
            a = cs.snapshot_access(db, user, snap_id, owner=True)
            cs.withdraw(db, a.snap, user)
            return {"deleted": snap_id}
        return await asyncio.to_thread(_run, work, write=True)

    @router.get("/api/chat-snapshots/{snap_id}/shares")
    async def list_chat_snapshot_shares(snap_id: str, request: Request) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(
            _run, lambda db: {"shares": cs.shares(db, cs.snapshot_access(db, user, snap_id, owner=True))})

    @router.post("/api/chat-snapshots/{snap_id}/shares")
    async def share_chat_snapshot(snap_id: str, request: Request, req: ShareBody) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(
            _run, lambda db: {"shares": cs.share(db, cs.snapshot_access(db, user, snap_id, owner=True),
                                                 req.model_dump())}, write=True)

    @router.delete("/api/chat-snapshots/{snap_id}/shares/{share_id}")
    async def unshare_chat_snapshot(snap_id: str, share_id: str, request: Request) -> Dict[str, Any]:
        user = _user(request)

        def work(db):
            a = cs.snapshot_access(db, user, snap_id, owner=True)
            cs.unshare(db, a, share_id)
            db.flush()
            return {"shares": [s for s in cs.shares(db, a) if s["id"] != share_id]}
        return await asyncio.to_thread(_run, work, write=True)

    return router
