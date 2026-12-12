# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2485` — the document template routes.

Registered onto the document router by `setup_document_routes`, so they sit
behind the same `document_editor` gate as every other document route. Every
rule about a template's text lives in `src/document_templates.py`, every rule
about who may use or change one in `src/template_access.py` (`B2559`), and
every rule about a brand kit in `src/brand_kits.py`; these handlers call
them and commit once.

  * `GET  /api/document-templates` — every template the caller can make
    copies from (their own, shared with them, their groups', everyone's),
    with where they can publish;
  * `GET  /api/document-templates/{id}` — one, with its text (and its
    versions, for someone who may change it);
  * `POST /api/document-templates` — keep a document's text as the caller's
    own template; a name already taken answers 409 unless `replace` is true;
  * `PUT  /api/document-templates/{id}` — a new version, by someone who may
    change it (`B2559`), with the parts of the page it locks;
  * `DELETE /api/document-templates/{id}` — the owner deletes their own; a
    published one is withdrawn by someone who may change it;
  * `POST /api/document-templates/{id}/fill` — the template filled with the
    writer's answers and its brand kit, as `{title, content, language,
    layout, template_id}`. The editor stores it through `POST /api/document`,
    the one door a new document comes in by. `B2560`: with `rows` for line
    items and `shown` for dates; it answers the worked-out totals and the
    numbers its series gave, and with `preview` takes no number and makes
    nothing, so the fill screen can show the totals as they are typed;
  * `POST /api/document-templates/{id}/publish` `{scope, group, locked}` — a
    copy of the owner's template for a group or for everyone;
  * `POST /api/document-templates/{id}/copy` — the template as the caller's
    own, unlocked;
  * `GET|POST /api/document-templates/{id}/shares`, `DELETE …/{share_id}` —
    the owner shares their own template with people or groups;
  * `GET /api/brand-kits`, `PUT /api/brand-kits/everyone`,
    `PUT /api/brand-kits/group/{group_id}` — the kits the caller can use, and
    keeping one.

A template the caller cannot reach is *not found*, as one that does not
exist.
"""

import asyncio
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal, DocumentTemplate, DocumentTemplateVersion
from routes.document.document_folder_routes import _reader, _writer
from src import access, brand_kits, page_layout   # `B2558`, `B2559`
from src import template_numbers   # `B2560`
from src import document_templates as dt
from src import template_access as ta
from src.auth_manager_access import shared_auth_manager
from src.owner_ids import owned as _owned  # `B2551`: account id first


class TemplateSave(BaseModel):
    name: str
    content: str
    description: Optional[str] = None
    language: Optional[str] = None
    replace: bool = False
    # `B2558`. The page every copy starts with: paper, margins, header and
    # footer (fields allowed), page numbers.
    layout: Optional[Dict[str, Any]] = None


class TemplateChange(BaseModel):
    """`B2559`. What changes in a new version; a field left out stays."""
    name: Optional[str] = None
    content: Optional[str] = None
    description: Optional[str] = None
    language: Optional[str] = None
    layout: Optional[Dict[str, Any]] = None
    locked: Optional[List[str]] = None


class TemplateFill(BaseModel):
    values: Dict[str, str] = {}
    # The writer's own date, as their device shows it: the server's clock may
    # be on another day in another time zone.
    today: str = ""
    # `B2560`. Each line item's rows, by its name (`Items`); a date field's
    # day as the writer's device writes it, beside the ISO date in `values`;
    # and `preview`, which works the totals out without making anything or
    # taking a number.
    rows: Dict[str, List[Dict[str, str]]] = {}
    shown: Dict[str, str] = {}
    preview: bool = False


class TemplatePublish(BaseModel):
    scope: str
    group: Optional[str] = None
    locked: List[str] = []


class TemplateShare(BaseModel):
    name: Optional[str] = None
    group: Optional[str] = None
    role: str = "viewer"


class BrandKitSave(BaseModel):
    name: str = ""
    logo: Optional[str] = None
    colors: Dict[str, str] = {}
    fonts: Dict[str, str] = {}
    address: str = ""


def _whole(content: str, layout) -> str:
    regions = page_layout.regions(layout)
    return content + ("\n\n" + "\n\n".join(regions) if regions else "")


def _fields(t: DocumentTemplate):
    """The fields a copy asks for: the text's, then any only its header or
    footer holds (`B2558`)."""
    return dt.fields_in(_whole(t.content or "", page_layout.loads(t.layout)))


def _summary(db, auth, t: DocumentTemplate, role: str, names: Dict[str, str], *,
             with_content: bool = False) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "id": t.id,
        "name": t.name,
        "description": t.description or "",
        "language": t.language or "markdown",
        "fields": _fields(t),
        "layout": page_layout.loads(t.layout),
        "use_count": t.use_count or 0,
        "updated_at": t.updated_at.isoformat() if t.updated_at else None,
        **ta.summary_extra(db, auth, t, role, names),
    }
    if with_content:
        out["content"] = t.content or ""
    return out


def _run(work: Callable[[Any, Any], Any], *, write: bool = False) -> Any:
    """One session, the refusals as HTTP answers, one commit."""
    db = SessionLocal()
    auth = shared_auth_manager()
    try:
        out = work(db, auth)
        if write:
            db.commit()
        return out
    except (ta.TemplateRefused, brand_kits.KitRefused) as e:
        db.rollback()
        raise HTTPException(e.status, e.sentence)
    except HTTPException:
        db.rollback()
        raise
    finally:
        db.close()


def _publish_to(db, auth, user: str) -> List[Dict[str, str]]:
    """The groups this person can publish a template to: those they run."""
    from core.database import Group, GroupMember
    query = db.query(Group).filter(Group.archived_at.is_(None)).join(
        GroupMember, GroupMember.group_id == Group.id).filter(
        GroupMember.account_id == auth.account_id(user), GroupMember.left_at.is_(None),
        GroupMember.role.in_(("owner", "manager")))
    return [{"id": g.id, "name": g.name} for g in query.order_by(Group.name).all()]


def _list(user: str) -> Dict[str, Any]:
    def work(db, auth):
        rows = ta.visible(db, auth, user)
        names = ta.group_names(db, [t.group_id for t, _ in rows])
        rows.sort(key=lambda r: (r[0].name or "").lower())
        return {"templates": [_summary(db, auth, t, role, names) for t, role in rows],
                "publish_to": _publish_to(db, auth, user),
                "everyone": brand_kits.may_publish_everyone(auth, user)}
    return _run(work)


def _get(user: str, template_id: str) -> Dict[str, Any]:
    def work(db, auth):
        t, role = ta.find(db, auth, user, template_id)
        out = _summary(db, auth, t, role, ta.group_names(db, [t.group_id]), with_content=True)
        if ta.RANK[role] >= ta.RANK["editor"]:
            out["versions"] = ta.versions(db, auth, t)
            # `B2560`. The numbers its series gave, and the next.
            series = dt.series_in([t.name or "", t.content or "", *page_layout.regions(page_layout.loads(t.layout))])
            if series:
                out["numbers"] = template_numbers.given(db, auth, template_numbers.scope_of(auth, t), series)
        return out
    return _run(work)


def _save(owner: str, req: TemplateSave) -> Dict[str, Any]:
    try:
        name = dt.clean_name(req.name)
        content = dt.clean_content(req.content)
        layout = page_layout.clean(req.layout)
        dt.fields_in(_whole(content, layout))   # raises when there are too many fields
    except (dt.TemplateError, page_layout.LayoutError) as e:
        raise HTTPException(400, str(e))

    def work(db, auth):
        # The caller's own templates only: a published copy has no owner.
        taken = next((t for t in db.query(DocumentTemplate).filter(_owned(DocumentTemplate, owner)).all()
                      if dt.same_name(t.name, name)), None)
        if taken and not req.replace:
            raise HTTPException(409, {"message": f"You already have a template called “{taken.name}”.",
                                      "id": taken.id, "name": taken.name})
        t = taken or DocumentTemplate(id=str(uuid.uuid4()), owner=owner, scope="personal", use_count=0)
        t.name = name
        t.content = content
        t.language = (req.language or "markdown")[:40]
        t.layout = page_layout.dumps(layout)
        if req.description is not None or not taken:
            t.description = dt.clean_description(req.description)
        if not taken:
            db.add(t)
        ta.keep_version(db, auth, owner, t, new=not taken)   # `B2559`: every save is a version
        return {**_summary(db, auth, t, "owner", {}), "replaced": bool(taken)}
    return _run(work, write=True)


def _change(user: str, template_id: str, req: TemplateChange) -> Dict[str, Any]:
    given = req.model_fields_set

    def work(db, auth):
        t, role = ta.find(db, auth, user, template_id, "editor")
        ta.change(db, auth, user, t, name=req.name, content=req.content, description=req.description,
                  language=req.language, layout=req.layout if "layout" in given else "keep",
                  locked=req.locked if "locked" in given else "keep")
        return _summary(db, auth, t, role, ta.group_names(db, [t.group_id]))
    return _run(work, write=True)


def _delete(user: str, template_id: str) -> Dict[str, Any]:
    def work(db, auth):
        t, role = ta.find(db, auth, user, template_id)
        if (t.scope or "personal") != "personal":
            ta.need(role, "editor")
            ta.withdraw(db, auth, user, t)
            return {"deleted": template_id, "withdrawn": True}
        ta.need(role, "owner")
        access.take_back_all(db, "template", t.id, owner_id=ta.owner_id_of(t), by=user, auth=auth)
        db.query(DocumentTemplateVersion).filter(DocumentTemplateVersion.template_id == t.id).delete()
        db.delete(t)
        return {"deleted": template_id}
    return _run(work, write=True)


def _me(auth, user: str) -> Dict[str, str]:
    """`B2560`. `{{me.name}}`, `{{me.title}}`, `{{me.email}}` and
    `{{me.department}}`: the writer's own profile, as they keep it."""
    p = auth.get_profile(user) if auth is not None else {}
    name = (p.get("display_name") or " ".join(x for x in (p.get("first_name"), p.get("last_name")) if x)
            or user)
    return {"me.name": name, "me.title": p.get("title") or "", "me.email": p.get("email") or "",
            "me.department": p.get("department") or ""}


def _fill(user: str, template_id: str, req: TemplateFill) -> Dict[str, Any]:
    def work(db, auth):
        t, _role = ta.find(db, auth, user, template_id)
        today = " ".join((req.today or "").split())[:40]
        # `B2559`. The brand kit the copy is made with: its group's, else
        # this install's. A template that uses it takes its look too.
        kit = brand_kits.kits_for_fill(db, t)
        built = {**brand_kits.built(kit), **_me(auth, user)}
        layout = page_layout.loads(t.layout)
        texts = [t.name or "", t.content or "", *page_layout.regions(layout)]
        # `B2560`. Each numbered series gives its next number: taken for a
        # document made, only looked at for a preview.
        scope_key = template_numbers.scope_of(auth, t)
        series = dt.series_in(texts)
        numbers = {s: (template_numbers.peek if req.preview else template_numbers.take)(db, scope_key, s)
                   for s in series}
        try:
            # One working-out for the name, the text, the header and the
            # footer (`B2558`): a total in the footer is the text's total.
            filled = dt.resolve(texts, req.values, today=today, built=built, rows=req.rows,
                                shown=req.shown, numbers=numbers, year=datetime.now().year,
                                check_required=not req.preview)
            content = dt.render(t.content or "", filled)
            title = dt.title_for(t.name, t.content or "", req.values, filled=filled)
            layout = page_layout.map_regions(layout, lambda text: dt.render(text, filled))
            look = brand_kits.style(kit)
            if look and any(str(k).startswith(("brand.", "group.")) for k in filled.specs):
                own = (layout or {}).get("style") or {}
                layout = page_layout.clean({**(layout or {}), "style": {**look, **own}})
        except (dt.TemplateError, page_layout.LayoutError) as e:
            raise HTTPException(400, str(e))
        shown = dt.numbers_given(texts, filled)
        out = {"title": title, "content": content, "language": t.language or "markdown",
               "layout": layout, "template_id": t.id, "template_version": t.version or 1,
               "locked": ta.locked_of(t), "computed": filled.computed(), "row_computed": filled.row_values(),
               "numbers": shown}
        if req.preview:
            out["preview"] = True
            return out
        for s in series:
            template_numbers.log(db, scope_key, s, numbers[s], shown.get(s) or str(numbers[s]),
                                 template=t, account_id=_account_id(auth, user))
        t.use_count = (t.use_count or 0) + 1
        return out
    return _run(work, write=not req.preview)


def _account_id(auth, user: str) -> Optional[str]:
    try:
        return auth.account_id(user)
    except Exception:  # noqa: BLE001 — an account with no id yet
        return None


def _publish(user: str, template_id: str, req: TemplatePublish) -> Dict[str, Any]:
    def work(db, auth):
        source, _role = ta.find(db, auth, user, template_id, "owner")
        if (source.scope or "personal") != "personal":
            raise HTTPException(400, "Publish your own template; this one is published already.")
        t = ta.publish(db, auth, user, source, req.model_dump())
        return _summary(db, auth, t, "editor", ta.group_names(db, [t.group_id]))
    return _run(work, write=True)


def _copy(user: str, template_id: str) -> Dict[str, Any]:
    def work(db, auth):
        t, _role = ta.find(db, auth, user, template_id)
        return _summary(db, auth, ta.copy_to_mine(db, auth, user, t), "owner", {})
    return _run(work, write=True)


def _own_personal(db, auth, user: str, template_id: str):
    t, _role = ta.find(db, auth, user, template_id, "owner")
    if (t.scope or "personal") != "personal":
        raise HTTPException(400, "A published template is for its group or everyone; it isn't shared one by one.")
    return t


def _shares(user: str, template_id: str) -> Dict[str, Any]:
    return _run(lambda db, auth: {"shares": ta.shares(db, auth, _own_personal(db, auth, user, template_id))})


def _share(user: str, template_id: str, req: TemplateShare) -> Dict[str, Any]:
    return _run(lambda db, auth: {"shares": ta.share(db, auth, user, _own_personal(db, auth, user, template_id),
                                                     req.model_dump())}, write=True)


def _unshare(user: str, template_id: str, share_id: str) -> Dict[str, Any]:
    return _run(lambda db, auth: {"shares": ta.unshare(db, auth, user, _own_personal(db, auth, user, template_id),
                                                       share_id)}, write=True)


def _kits(user: str) -> Dict[str, Any]:
    return _run(lambda db, auth: brand_kits.readable(db, auth, user))


def _save_kit(user: str, group_id: Optional[str], req: BrandKitSave, upload_handler) -> Dict[str, Any]:
    return _run(lambda db, auth: brand_kits.save(db, auth, user, group_id, req.model_dump(), upload_handler),
                write=True)


def register_document_template_routes(router: APIRouter, upload_handler=None) -> None:
    @router.get("/api/document-templates")
    async def list_document_templates(request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_list, _reader(request))

    @router.get("/api/document-templates/{template_id}")
    async def get_document_template(template_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_get, _reader(request), template_id)

    @router.post("/api/document-templates")
    async def save_document_template(request: Request, req: TemplateSave) -> Dict[str, Any]:
        return await asyncio.to_thread(_save, _writer(request), req)

    @router.put("/api/document-templates/{template_id}")
    async def change_document_template(template_id: str, request: Request, req: TemplateChange) -> Dict[str, Any]:
        return await asyncio.to_thread(_change, _writer(request), template_id, req)

    @router.delete("/api/document-templates/{template_id}")
    async def delete_document_template(template_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_delete, _writer(request), template_id)

    @router.post("/api/document-templates/{template_id}/fill")
    async def fill_document_template(template_id: str, request: Request, req: TemplateFill) -> Dict[str, Any]:
        return await asyncio.to_thread(_fill, _writer(request), template_id, req)

    @router.post("/api/document-templates/{template_id}/publish")
    async def publish_document_template(template_id: str, request: Request, req: TemplatePublish) -> Dict[str, Any]:
        return await asyncio.to_thread(_publish, _writer(request), template_id, req)

    @router.post("/api/document-templates/{template_id}/copy")
    async def copy_document_template(template_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_copy, _writer(request), template_id)

    @router.get("/api/document-templates/{template_id}/shares")
    async def list_document_template_shares(template_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_shares, _reader(request), template_id)

    @router.post("/api/document-templates/{template_id}/shares")
    async def share_document_template(template_id: str, request: Request, req: TemplateShare) -> Dict[str, Any]:
        return await asyncio.to_thread(_share, _writer(request), template_id, req)

    @router.delete("/api/document-templates/{template_id}/shares/{share_id}")
    async def unshare_document_template(template_id: str, share_id: str, request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_unshare, _writer(request), template_id, share_id)

    @router.get("/api/brand-kits")
    async def list_brand_kits(request: Request) -> Dict[str, Any]:
        return await asyncio.to_thread(_kits, _reader(request))

    @router.put("/api/brand-kits/everyone")
    async def save_everyone_brand_kit(request: Request, req: BrandKitSave) -> Dict[str, Any]:
        return await asyncio.to_thread(_save_kit, _writer(request), None, req, upload_handler)

    @router.put("/api/brand-kits/group/{group_id}")
    async def save_group_brand_kit(group_id: str, request: Request, req: BrandKitSave) -> Dict[str, Any]:
        return await asyncio.to_thread(_save_kit, _writer(request), group_id, req, upload_handler)
