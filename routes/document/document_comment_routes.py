# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2488` — comments on a document; `B2557` — and who it is shared with.

Registered onto the document router by `setup_document_routes`, behind the
same `document_editor` gate as every other document route. Who may read or
write what is `src/document_access.py`'s answer (team collaboration plan,
phase 6): a document that is neither the caller's nor shared with them is
*not found*. A viewer reads the comments, a commenter also writes and
replies, an editor also resolves any thread; a comment's words are its
author's to change, and its author's or the owner's to delete.

  * `GET    /api/document/{doc_id}/comments` — open threads first, then the
    resolved ones, each thread's replies after it;
  * `POST   /api/document/{doc_id}/comments` — `{quote, prefix, position, body}`,
    or `{reply_to, body}` for a reply;
  * `PATCH  /api/document/{doc_id}/comments/{comment_id}` — a new `body`,
    `resolved`, or a new anchor once the editor has found the words again;
  * `DELETE /api/document/{doc_id}/comments/{comment_id}`;
  * `GET    /api/document/{doc_id}/shares`, `POST` `{name|group, role}`,
    `DELETE /api/document/{doc_id}/shares/{share_id}` — the owner's;
  * `GET    /api/documents/shared/with-me` — *Shared with you*.
"""

import asyncio
import logging
from typing import Any, Callable, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal
from routes.document.document_folder_routes import _reader, _writer
from src import document_access as da
from src.design_access import AccessRefused

logger = logging.getLogger(__name__)


class CommentCreate(BaseModel):
    quote: str = ""
    prefix: str = ""
    position: int = 0
    body: str
    reply_to: Optional[str] = None


class CommentUpdate(BaseModel):
    body: Optional[str] = None
    resolved: Optional[bool] = None
    quote: Optional[str] = None
    prefix: Optional[str] = None
    position: Optional[int] = None


class ShareBody(BaseModel):
    name: Optional[str] = None
    group: Optional[str] = None
    role: str = "viewer"


def _run(user: str, doc_id: str, at_least: str, work: Callable[[Any, Any], Any], *, write: bool = False) -> Any:
    """Open the document for `user` at `at_least`, do `work`, and commit when
    it writes. A refusal is its own status and sentence."""
    db = SessionLocal()
    try:
        access = da.document_access(db, user, doc_id, at_least)
        out = work(db, access)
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
        logger.warning("A document comment or share failed: %s: %s", type(e).__name__, e)
        raise HTTPException(500, "That didn't save. Try again.")
    finally:
        db.close()


def _list(user: str, doc_id: str) -> Dict[str, Any]:
    return _run(user, doc_id, "viewer", lambda db, a: {"comments": da.list_comments(db, a), "role": a.role})


def _create(user: str, doc_id: str, req: CommentCreate) -> Dict[str, Any]:
    def work(db, a):
        row = da.create_comment(db, a, body=req.body, quote=req.quote, prefix=req.prefix,
                                position=req.position, reply_to=req.reply_to)
        db.commit()
        db.refresh(row)
        return da.comment_view(db, a, row)
    return _run(user, doc_id, "commenter", work)


def _update(user: str, doc_id: str, comment_id: str, req: CommentUpdate) -> Dict[str, Any]:
    def work(db, a):
        row = da.update_comment(db, a, comment_id, body=req.body, resolved=req.resolved,
                                quote=req.quote, prefix=req.prefix, position=req.position)
        db.commit()
        db.refresh(row)
        return da.comment_view(db, a, row)
    return _run(user, doc_id, "viewer", work)


def _delete(user: str, doc_id: str, comment_id: str) -> Dict[str, Any]:
    def work(db, a):
        da.delete_comment(db, a, comment_id)
        return {"deleted": comment_id}
    return _run(user, doc_id, "viewer", work, write=True)


def _shares(user: str, doc_id: str) -> Dict[str, Any]:
    return _run(user, doc_id, "owner", lambda db, a: {"shares": da.shares(db, a)})


def _share(user: str, doc_id: str, req: ShareBody) -> Dict[str, Any]:
    return _run(user, doc_id, "owner", lambda db, a: {"shares": da.share(db, a, req.model_dump())}, write=True)


def _unshare(user: str, doc_id: str, share_id: str) -> Dict[str, Any]:
    def work(db, a):
        da.unshare(db, a, share_id)
        db.flush()
        return {"shares": [s for s in da.shares(db, a) if s["id"] != share_id]}
    return _run(user, doc_id, "owner", work, write=True)


def _with_me(user: str) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        return {"documents": da.shared_with(db, user)}
    finally:
        db.close()


def register_document_comment_routes(router: APIRouter) -> None:
    @router.get("/api/document/{doc_id}/comments")
    async def list_document_comments(doc_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_list, _reader(request), doc_id)

    @router.post("/api/document/{doc_id}/comments")
    async def create_document_comment(doc_id: str, request: Request, req: CommentCreate) -> Dict[str, Any]:
        return await asyncio.to_thread(_create, _writer(request), doc_id, req)

    @router.patch("/api/document/{doc_id}/comments/{comment_id}")
    async def update_document_comment(doc_id: str, comment_id: str, request: Request,
                                      req: CommentUpdate) -> Dict[str, Any]:
        return await asyncio.to_thread(_update, _writer(request), doc_id, comment_id, req)

    @router.delete("/api/document/{doc_id}/comments/{comment_id}")
    async def delete_document_comment(doc_id: str, comment_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_delete, _writer(request), doc_id, comment_id)

    @router.get("/api/document/{doc_id}/shares")
    async def list_document_shares(doc_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_shares, _reader(request), doc_id)

    @router.post("/api/document/{doc_id}/shares")
    async def share_document(doc_id: str, request: Request, req: ShareBody) -> Dict[str, Any]:
        return await asyncio.to_thread(_share, _writer(request), doc_id, req)

    @router.delete("/api/document/{doc_id}/shares/{share_id}")
    async def unshare_document(doc_id: str, share_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_unshare, _writer(request), doc_id, share_id)

    @router.get("/api/documents/shared/with-me")
    async def documents_shared_with_me(request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_with_me, _reader(request))
