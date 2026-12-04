# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2405`: a person's tags on their chats.

    POST   /api/session/{sid}/tags            {"tag": "..."}: add (pinned)
    PATCH  /api/session/{sid}/tags/{slug}     {"tag": "..."} rename, {"pinned": bool}
    DELETE /api/session/{sid}/tags/{slug}     take it off
    GET    /api/session/{sid}/tags/history    the chat's tag history (`B2407`)

Every rule (whose chat, how a tag is spelled, pinned means the person's) is in
`src/chat_tags.py`; these routes only say who is asking. A person's own cookie
session tags; an API token does not (`require_user`). A chat's tags reach the
sidebar on `/api/sessions`, every tagged chat on its first page, so there is no
separate read here. The tag history has its own read, for its sheet.

`B2408`: after every change, the memories this chat produced carry its tags as
they now stand (`chat_tags.sync_memories`), so recall by tag follows the person's
own edits as well as the model's.
"""
from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from core.database import SessionLocal
from src import chat_tags
from src.auth_helpers import require_user


class TagIn(BaseModel):
    tag: str = Field(..., max_length=200)


class TagChange(BaseModel):
    tag: Optional[str] = Field(default=None, max_length=200)
    pinned: Optional[bool] = None


logger = logging.getLogger(__name__)


def _answer(fn):
    db = SessionLocal()
    try:
        return fn(db)
    except chat_tags.TagRefused as refused:
        db.rollback()
        raise HTTPException(refused.status, refused.sentence)
    finally:
        db.close()


def setup_tag_routes(memory_manager=None) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["tags"])

    def _synced(user, sid, tags):
        """`B2408`. The chat's memories take its tags. A memory store that
        cannot be read is left as it is: the tag change stands either way."""
        if memory_manager is not None:
            try:
                chat_tags.sync_memories(memory_manager, user, sid, [t["slug"] for t in tags])
            except Exception:
                logger.warning("Could not give chat %s's memories its tags", sid, exc_info=True)
        return tags

    @router.post("/session/{sid}/tags")
    def add_tag(sid: str, body: TagIn, user: str = Depends(require_user)):
        def write(db):
            tag = chat_tags.add(db, user, sid, body.tag)
            tags = chat_tags.tags_for(db, user, [sid]).get(sid, [])
            return {"tag": tag.as_dict(), "tags": _synced(user, sid, tags)}
        return _answer(write)

    @router.patch("/session/{sid}/tags/{slug}")
    def change_tag(sid: str, slug: str, body: TagChange, user: str = Depends(require_user)):
        if body.tag is None and body.pinned is None:
            raise HTTPException(400, "Say the tag's new words, or whether it is pinned.")

        def write(db):
            current = slug
            if body.tag is not None:
                current = chat_tags.rename(db, user, sid, slug, body.tag).slug
            if body.pinned is not None:
                chat_tags.set_pinned(db, user, sid, current, body.pinned)
            return {"tags": _synced(user, sid, chat_tags.tags_for(db, user, [sid]).get(sid, []))}
        return _answer(write)

    @router.delete("/session/{sid}/tags/{slug}")
    def remove_tag(sid: str, slug: str, user: str = Depends(require_user)):
        def write(db):
            chat_tags.remove(db, user, sid, slug)
            return {"tags": _synced(user, sid, chat_tags.tags_for(db, user, [sid]).get(sid, []))}
        return _answer(write)

    @router.get("/session/{sid}/tags/history")
    def tag_history(sid: str, user: str = Depends(require_user)):
        """`B2407`. Every change to the chat's tags, newest first: who made
        it (the person or the model), and the model's reason."""
        return _answer(lambda db: {"history": chat_tags.history(db, user, sid)})

    return router
