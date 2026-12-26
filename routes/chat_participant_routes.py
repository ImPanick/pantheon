# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2562` · People in a chat, live (`src/chat_participants.py`).

* ``GET|POST /api/session/{sid}/participants`` and
  ``DELETE /api/session/{sid}/participants/{share_id}``: who the chat
  reaches, to read or to send; its owner's.
* ``GET /api/shared-chats``: the chats others brought the caller into.
* ``GET /api/shared-chats/{sid}?after=N``: the chat as its participants see
  it, from its Nth message on; ``/watch`` waits up to ``wait`` seconds for
  something new (a message, or an answer starting or ending) first.

A participant who may send sends through ``POST /api/chat_stream``, as its
owner does; the route lets them in (`routes/chat_routes.py`).
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal
from src import chat_participants as cp
from src.auth_helpers import effective_user, require_chat_api_token_scope
from src.design_access import AccessRefused

logger = logging.getLogger(__name__)

#: The longest a watch waits before it answers with nothing new.
WAIT_MAX = 25.0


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


def setup_chat_participant_routes(session_manager) -> APIRouter:
    # `effective_user` answers a token with its owner, so the scope is asked
    # first, as it is on the chat, session and history routers.
    router = APIRouter(dependencies=[Depends(require_chat_api_token_scope)])

    def _history(sid: str):
        try:
            return list(getattr(session_manager.get_session(sid), "history", None) or [])
        except KeyError:
            raise AccessRefused(cp.NOT_FOUND, 404)

    def _running(sid: str) -> bool:
        from src import agent_runs
        try:
            return bool(agent_runs.is_active(sid))
        except Exception:  # noqa: BLE001 — no run table, no run
            return False

    def _read(user: str, sid: str, after: int, *, opening: bool = False) -> Dict[str, Any]:
        def work(db):
            chat, role = cp.chat_access(db, user, sid)
            if role != "owner" and getattr(chat, "label_set", None):
                # `B2563`: through the key wrapped for them, and audited.
                history = cp.labeled_history(db, chat, user)
                if opening:
                    cp.audit_open(chat, role, user)
            else:
                history = _history(sid)
            return cp.view(db, chat, role, user, history, after=after, running=_running(sid))
        return _run(work)

    @router.get("/api/session/{sid}/participants")
    async def list_participants(sid: str, request: Request) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(_run, lambda db: {"shares": cp.shares(db, user, sid)})

    @router.post("/api/session/{sid}/participants")
    async def add_participant(sid: str, request: Request, req: ShareBody) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(
            _run, lambda db: {"shares": cp.share(db, user, sid, req.model_dump())}, write=True)

    @router.delete("/api/session/{sid}/participants/{share_id}")
    async def remove_participant(sid: str, share_id: str, request: Request) -> Dict[str, Any]:
        user = _user(request)

        def work(db):
            cp.unshare(db, user, sid, share_id)
            db.flush()
            return {"shares": [s for s in cp.shares(db, user, sid) if s["id"] != share_id]}
        return await asyncio.to_thread(_run, work, write=True)

    @router.get("/api/shared-chats")
    async def list_shared_chats(request: Request) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(_run, lambda db: {"shared": cp.listing(db, user)})

    @router.get("/api/shared-chats/{sid}")
    async def read_shared_chat(sid: str, request: Request, after: int = 0) -> Dict[str, Any]:
        user = _user(request)
        return await asyncio.to_thread(lambda: _read(user, sid, after, opening=True))

    @router.get("/api/shared-chats/{sid}/watch")
    async def watch_shared_chat(sid: str, request: Request, after: int = 0, running: int = 0,
                                wait: float = WAIT_MAX) -> Dict[str, Any]:
        """Answers once the chat has a message past ``after`` or an answer has
        started or ended (``running`` is what the caller last saw), or after
        ``wait`` seconds with nothing new. Access is checked on every answer,
        so a share taken back ends the watch."""
        user = _user(request)
        deadline = time.monotonic() + max(0.0, min(float(wait), WAIT_MAX))
        while True:
            out = await asyncio.to_thread(_read, user, sid, after)
            if out["messages"] or bool(out["running"]) != bool(running) or time.monotonic() >= deadline:
                return out
            if await request.is_disconnected():
                return out
            from src.jitter import sleep_jittered
            await sleep_jittered(1.0)

    return router
