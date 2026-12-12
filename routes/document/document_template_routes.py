# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2485` — the document template routes.

Registered onto the document router by `setup_document_routes`, so they sit
behind the same `document_editor` gate as every other document route. Every
rule about a template's text lives in `src/document_templates.py`; these
handlers find whose templates they are, call it, and commit once.

  * `GET  /api/document-templates` — the caller's templates, with their fields;
  * `GET  /api/document-templates/{id}` — one, with its text;
  * `POST /api/document-templates` — keep a document's text as a template; a
    name already taken answers 409 unless `replace` is true;
  * `DELETE /api/document-templates/{id}`;
  * `POST /api/document-templates/{id}/fill` — the template filled with the
    writer's answers, as `{title, content, language}`. The editor stores it
    through `POST /api/document`, the one door a new document comes in by.

Every query is scoped to the caller (`_scope`, as the folder routes), so one
person's templates are never another's.
"""

from src.owner_ids import owned as _owned  # `B2551`: account id first
import asyncio
import uuid
from typing import Any, Dict, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal, DocumentTemplate
from routes.document.document_folder_routes import _reader, _writer
from src import document_templates as dt
from src import page_layout   # `B2558`


class TemplateSave(BaseModel):
    name: str
    content: str
    description: Optional[str] = None
    language: Optional[str] = None
    replace: bool = False
    # `B2558`. The page every copy starts with: paper, margins, header and
    # footer (fields allowed), page numbers.
    layout: Optional[Dict[str, Any]] = None


class TemplateFill(BaseModel):
    values: Dict[str, str] = {}
    # The writer's own date, as their device shows it: the server's clock may
    # be on another day in another time zone.
    today: str = ""


def _fields(t: DocumentTemplate):
    """The fields a copy asks for: the text's, then any only its header or
    footer holds (`B2558`)."""
    return dt.fields_in(_whole(t.content or "", page_layout.loads(t.layout)))


def _whole(content: str, layout) -> str:
    regions = page_layout.regions(layout)
    return content + ("\n\n" + "\n\n".join(regions) if regions else "")


def _summary(t: DocumentTemplate, *, with_content: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "id": t.id,
        "name": t.name,
        "description": t.description or "",
        "language": t.language or "markdown",
        "fields": _fields(t),
        "layout": page_layout.loads(t.layout),
        "use_count": t.use_count or 0,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
    }
    if with_content:
        out["content"] = t.content or ""
    return out


def _own(db, owner: str, template_id: str) -> DocumentTemplate:
    t = (db.query(DocumentTemplate)
         .filter(DocumentTemplate.id == template_id, _owned(DocumentTemplate, owner))
         .first())
    if not t:
        raise HTTPException(404, "Template not found")
    return t


def _list(owner: str) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        rows = (db.query(DocumentTemplate)
                .filter(_owned(DocumentTemplate, owner))
                .order_by(DocumentTemplate.name)
                .all())
        return {"templates": [_summary(t) for t in rows]}
    finally:
        db.close()


def _get(owner: str, template_id: str) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        return _summary(_own(db, owner, template_id), with_content=True)
    finally:
        db.close()


def _save(owner: str, req: TemplateSave) -> Dict[str, Any]:
    try:
        name = dt.clean_name(req.name)
        content = dt.clean_content(req.content)
        layout = page_layout.clean(req.layout)
        dt.fields_in(_whole(content, layout))   # raises when there are too many fields
    except (dt.TemplateError, page_layout.LayoutError) as e:
        raise HTTPException(400, str(e))
    db = SessionLocal()
    try:
        taken = next((t for t in db.query(DocumentTemplate).filter(_owned(DocumentTemplate, owner)).all()
                      if dt.same_name(t.name, name)), None)
        if taken and not req.replace:
            raise HTTPException(409, {"message": f"You already have a template called “{taken.name}”.",
                                      "id": taken.id, "name": taken.name})
        t = taken or DocumentTemplate(id=str(uuid.uuid4()), owner=owner, use_count=0)
        t.name = name
        t.content = content
        t.language = (req.language or "markdown")[:40]
        t.layout = page_layout.dumps(layout)
        if req.description is not None or not taken:
            t.description = dt.clean_description(req.description)
        if not taken:
            db.add(t)
        db.commit()
        db.refresh(t)
        return {**_summary(t), "replaced": bool(taken)}
    except HTTPException:
        db.rollback()
        raise
    except Exception as e:
        db.rollback()
        raise HTTPException(500, f"Could not save the template: {e}")
    finally:
        db.close()


def _delete(owner: str, template_id: str) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        t = _own(db, owner, template_id)
        db.delete(t)
        db.commit()
        return {"deleted": template_id}
    finally:
        db.close()


def _fill(owner: str, template_id: str, req: TemplateFill) -> Dict[str, Any]:
    db = SessionLocal()
    try:
        t = _own(db, owner, template_id)
        today = " ".join((req.today or "").split())[:40]
        try:
            content = dt.fill(t.content or "", req.values, today=today)
            title = dt.title_for(t.name, t.content or "", req.values, today=today)
            # `B2558`. The header and footer take the same answers; a field
            # only they hold has its default from them.
            layout = page_layout.loads(t.layout)
            whole = _whole(t.content or "", layout)
            defaults = {f["name"]: f["default"] for f in dt.fields_in(whole) if f["default"]}
            values = {**defaults, **{k: v for k, v in (req.values or {}).items() if v}}
            layout = page_layout.map_regions(layout, lambda text: dt.fill(text, values, today=today))
        except dt.TemplateError as e:
            raise HTTPException(400, str(e))
        t.use_count = (t.use_count or 0) + 1
        db.commit()
        return {"title": title, "content": content, "language": t.language or "markdown",
                "layout": layout, "template_id": t.id}
    finally:
        db.close()


def register_document_template_routes(router: APIRouter) -> None:
    @router.get("/api/document-templates")
    async def list_document_templates(request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_list, _reader(request))

    @router.get("/api/document-templates/{template_id}")
    async def get_document_template(template_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_get, _reader(request), template_id)

    @router.post("/api/document-templates")
    async def save_document_template(request: Request, req: TemplateSave) -> Dict[str, Any]:
        return await asyncio.to_thread(_save, _writer(request), req)

    @router.delete("/api/document-templates/{template_id}")
    async def delete_document_template(template_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_delete, _writer(request), template_id)

    @router.post("/api/document-templates/{template_id}/fill")
    async def fill_document_template(template_id: str, request: Request, req: TemplateFill) -> Dict[str, Any]:
        return await asyncio.to_thread(_fill, _writer(request), template_id, req)
