# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2488` — comments on a document.

Registered onto the document router by `setup_document_routes`, behind the
same `document_editor` gate as every other document route. Every comment
belongs to a document its caller owns (`_verify_doc_owner`), so a person
reads and writes comments only on their own documents. The rules for a
comment's text live in `src/document_comments.py`.

  * `GET    /api/document/{doc_id}/comments` — open comments first, then the
    resolved ones;
  * `POST   /api/document/{doc_id}/comments` — `{quote, prefix, position, body}`;
  * `PATCH  /api/document/{doc_id}/comments/{comment_id}` — a new `body`,
    `resolved`, or a new anchor once the editor has found the words again;
  * `DELETE /api/document/{doc_id}/comments/{comment_id}`.
"""

import asyncio
import logging
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal, Document, DocumentComment
from routes.document.document_folder_routes import _reader, _writer
from routes.document.document_helpers import _verify_doc_owner
from src import document_comments as dc

logger = logging.getLogger(__name__)


class CommentCreate(BaseModel):
    quote: str
    prefix: str = ""
    position: int = 0
    body: str


class CommentUpdate(BaseModel):
    body: Optional[str] = None
    resolved: Optional[bool] = None
    quote: Optional[str] = None
    prefix: Optional[str] = None
    position: Optional[int] = None


def _owned_doc(db, owner: str, doc_id: str) -> Document:
    doc = db.query(Document).filter(Document.id == doc_id).first()
    if not doc:
        raise HTTPException(404, "Document not found")
    _verify_doc_owner(db, doc, owner)
    return doc


def _own(db, owner: str, doc_id: str, comment_id: str) -> DocumentComment:
    _owned_doc(db, owner, doc_id)
    c = (db.query(DocumentComment)
         .filter(DocumentComment.id == comment_id, DocumentComment.document_id == doc_id)
         .first())
    if not c:
        raise HTTPException(404, "Comment not found")
    return c


def _list(owner: str, doc_id: str) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        _owned_doc(db, owner, doc_id)
        rows = db.query(DocumentComment).filter(DocumentComment.document_id == doc_id).all()
        return {"comments": [dc.summary(c) for c in dc.ordered(rows)]}
    finally:
        db.close()


def _create(owner: str, doc_id: str, req: CommentCreate) -> Dict[str, Any]:
    try:
        body = dc.clean_body(req.body)
        anchor = dc.clean_anchor(req.quote, req.prefix, req.position)
    except dc.CommentError as e:
        raise HTTPException(400, str(e))
    db = SessionLocal()
    try:
        _owned_doc(db, owner, doc_id)
        c = DocumentComment(id=str(uuid.uuid4()), document_id=doc_id, owner=owner,
                            body=body, resolved=False, **anchor)
        db.add(c)
        db.commit()
        db.refresh(c)
        return dc.summary(c)
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        logger.warning("Could not keep a document comment: %s: %s", type(e).__name__, e)
        raise HTTPException(500, "Could not keep the comment. Try again.")
    finally:
        db.close()


def _update(owner: str, doc_id: str, comment_id: str, req: CommentUpdate) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        c = _own(db, owner, doc_id, comment_id)
        try:
            if req.body is not None:
                c.body = dc.clean_body(req.body)
            if req.quote is not None:
                anchor = dc.clean_anchor(req.quote, req.prefix if req.prefix is not None else c.prefix,
                                         req.position if req.position is not None else c.position)
                c.quote, c.prefix, c.position = anchor["quote"], anchor["prefix"], anchor["position"]
        except dc.CommentError as e:
            raise HTTPException(400, str(e))
        if req.resolved is not None:
            c.resolved = bool(req.resolved)
        db.commit()
        db.refresh(c)
        return dc.summary(c)
    finally:
        db.close()


def _delete(owner: str, doc_id: str, comment_id: str) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        c = _own(db, owner, doc_id, comment_id)
        db.delete(c)
        db.commit()
        return {"deleted": comment_id}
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
