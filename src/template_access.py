# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2559` · Who may use, change and publish a document template.

Team collaboration plan, phase 6b (the owner, 2026-12-11: *"A user (or group)
should be able to create templates as well for themselves or their group, or
organization to use as a whole… Be it invoice templates, letterheads etc.."*).
A template is one of three kinds (`DocumentTemplate.scope`):

* **personal** — its owner's. They can share it (`src.access`, kind
  `template`) with people or groups as a *viewer*, who makes copies from it,
  or an *editor*, who also changes it. Only the owner shares, publishes or
  deletes it.
* **group** — published to one group: a copy the group owns, not any one
  person. Every member makes copies from it; the group's owners and managers
  change, lock and withdraw it (an admin joins the group first).
* **everyone** — published to this install. Every account makes copies; an
  admin, or anyone given `can_publish_templates`, changes and withdraws it.
  It must hold no one's personal details (`personal_details`).

A published copy has no `owner`, so erasing the account that published it
leaves it for the group (control C28); it names its source and who published
it, which reads as "Former member" once that account is gone. Publishing
keeps the author's own template as it was.

**Locks.** A published template can lock its header, its footer and the rest
of its page (`page_layout.PARTS`). A document made from it records the
template, the version and the locked parts, and its page setup keeps a locked
part as it came (`routes/document/document_routes.py`). Anyone can still copy
the template into their own, unlocked.

**Versions.** Every save keeps a version (`DocumentTemplateVersion`); a
document says which one it was made from.

Every publish, change, lock and withdrawal is a row of the access audit
(control C33). Pure rules over a session; the routes commit.
"""
from __future__ import annotations

import json
import re
import uuid
from typing import Any, Dict, Iterable, List, Optional

from src import access, brand_kits, page_layout
from src import document_templates as dt

SCOPES = ("personal", "group", "everyone")
RANK = {"viewer": 1, "editor": 2, "owner": 3}
SHARE_ROLES = ("viewer", "editor")
SHARES_MAX = 50
FORMER_MEMBER = "Former member"

# From the start of a run of its characters, once: a long run with no `@` was
# read again from each of them.
_EMAIL = re.compile(r"(?<![A-Za-z0-9._%+\-])[A-Za-z0-9._%+\-]++@[A-Za-z0-9.\-]+\.[A-Za-z]{2,}")
# A phone number: eight or more digits, with the spaces, dots, dashes and
# brackets people write them with.
_PHONE = re.compile(r"(?<![\w])\+?\(?\d(?:[\d\s().\-]{6,}\d)(?![\w])")


class TemplateRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _now():
    from core.database import utcnow_naive
    return utcnow_naive()


def _aid(auth, user: Optional[str]) -> Optional[str]:
    return auth.account_id(user) if user else None


def owner_id_of(t) -> Optional[str]:
    if t.owner_id:
        return t.owner_id
    from src.owner_ids import account_id_of
    return account_id_of(t.owner) if t.owner else None


def locked_of(t) -> List[str]:
    try:
        return page_layout.clean_parts(t.locked)
    except page_layout.LayoutError:
        return []


# ── the one answer ──────────────────────────────────────────────────────────

def role_on(db, auth, user: Optional[str], t) -> Optional[str]:
    """`owner`, `editor`, `viewer`, or None (which every route answers as
    *not found*). A withdrawn template is None to everyone."""
    from src.owner_ids import owns
    if not user or t is None or t.withdrawn_at is not None:
        return None
    scope = t.scope or "personal"
    if scope == "personal":
        if owns(t, user):
            return "owner"
        role = access.resolve(db, _aid(auth, user), "template", t.id, owner_id=owner_id_of(t))
        if role is None:
            return None
        return "editor" if access.RANK.get(role, 0) >= access.RANK["editor"] else "viewer"
    if scope == "group":
        if brand_kits.may_run_group(db, auth, user, t.group_id):
            return "editor"
        return "viewer" if brand_kits.may_read(db, auth, user, t.group_id) else None
    if scope == "everyone":
        return "editor" if brand_kits.may_publish_everyone(auth, user) else "viewer"
    return None


def need(role: Optional[str], at_least: str) -> None:
    if role is None:
        raise TemplateRefused("Template not found", 404)
    if RANK.get(role, 0) < RANK[at_least]:
        raise TemplateRefused("Only its owner can do that." if at_least == "owner"
                              else "You can make copies of this template, not change it.", 403)


def find(db, auth, user: Optional[str], template_id: str, at_least: str = "viewer"):
    from core.database import DocumentTemplate
    t = db.query(DocumentTemplate).filter(DocumentTemplate.id == str(template_id or "")).first()
    role = role_on(db, auth, user, t)
    need(role, at_least)
    return t, role


# ── what a person sees ──────────────────────────────────────────────────────

def _published_by(auth, t) -> Optional[str]:
    if not t.published_by_id:
        return None
    return auth.username_for_id(t.published_by_id) or FORMER_MEMBER


def summary_extra(db, auth, t, role: str, group_names: Dict[str, str]) -> Dict[str, Any]:
    return {"scope": t.scope or "personal", "role": role, "version": t.version or 1,
            "locked": locked_of(t), "group": t.group_id, "group_name": group_names.get(t.group_id or ""),
            "published_by": _published_by(auth, t), "source_id": t.source_id,
            "shared_by": (auth.username_for_id(owner_id_of(t)) or t.owner)
            if (t.scope or "personal") == "personal" and role != "owner" else None}


def visible(db, auth, user: str) -> List[tuple]:
    """Every template this person can make copies from, as `(row, role)`:
    their own, those shared with them, their groups' and everyone's."""
    from core.database import DocumentTemplate
    from src.groups import groups_of
    from src.owner_ids import owned
    out: Dict[str, tuple] = {}
    for t in db.query(DocumentTemplate).filter(owned(DocumentTemplate, user),
                                               DocumentTemplate.withdrawn_at.is_(None)).all():
        if (t.scope or "personal") == "personal":
            out[t.id] = (t, "owner")
    refs = {g.ref for g in access.reaching(db, _aid(auth, user), ("template",))}
    mine = groups_of(_aid(auth, user))
    query = db.query(DocumentTemplate).filter(DocumentTemplate.withdrawn_at.is_(None))
    shared = query.filter(DocumentTemplate.id.in_(list(refs) or [""])).all()
    published = query.filter((DocumentTemplate.scope == "everyone")
                             | ((DocumentTemplate.scope == "group")
                                & DocumentTemplate.group_id.in_(mine or [""]))).all()
    for t in shared + published:
        if t.id in out:
            continue
        role = role_on(db, auth, user, t)
        if role:
            out[t.id] = (t, role)
    return list(out.values())


def group_names(db, ids: Iterable[Optional[str]]) -> Dict[str, str]:
    from core.database import Group
    wanted = [i for i in set(ids) if i]
    if not wanted:
        return {}
    return {g.id: g.name for g in db.query(Group).filter(Group.id.in_(wanted)).all()}


# ── sharing a personal template ─────────────────────────────────────────────

def shares(db, auth, t) -> List[Dict[str, Any]]:
    return access.shares_on(db, "template", t.id, owner_id=owner_id_of(t), auth=auth)


def share(db, auth, user: str, t, body: Any) -> List[Dict[str, Any]]:
    body = body if isinstance(body, dict) else {}
    role = str(body.get("role") or "viewer").strip().lower()
    if role not in SHARE_ROLES:
        raise TemplateRefused("A template is shared to make copies from (viewer) or to change too (editor).")
    try:
        kind, principal = access.principal_of(user, body)
        access.give(db, kind="template", ref=t.id, owner_id=owner_id_of(t), principal_kind=kind,
                    principal_id=principal, role=role, by=user, label=t.name[:120], cap=SHARES_MAX, auth=auth)
    except access.GrantRefused as e:
        raise TemplateRefused(e.sentence, e.status)
    db.flush()
    return shares(db, auth, t)


def unshare(db, auth, user: str, t, share_id: str) -> List[Dict[str, Any]]:
    row = access.live_grant(db, share_id)
    if row is None or row.kind != "template" or row.ref != t.id or row.owner_id != owner_id_of(t):
        raise TemplateRefused("There is no such share of this template.", 404)
    access.take_back(db, row, by=user, auth=auth)
    db.flush()
    return [s for s in shares(db, auth, t) if s["id"] != share_id]


# ── publishing ──────────────────────────────────────────────────────────────

def may_publish(db, auth, user: str, scope: str, group_id: Optional[str]) -> bool:
    if scope == "group":
        return brand_kits.may_run_group(db, auth, user, group_id)
    if scope == "everyone":
        return brand_kits.may_publish_everyone(auth, user)
    return False


def personal_details(auth, user: Optional[str], text: str) -> Optional[str]:
    """What in a template for everyone looks like someone's personal
    details: an email address, a phone number, or the publisher's own name
    from their profile. None when there is nothing."""
    if _EMAIL.search(text or ""):
        return "an email address"
    for m in _PHONE.finditer(text or ""):
        if sum(c.isdigit() for c in m.group(0)) >= 8:
            return "a phone number"
    profile = {}
    try:
        profile = auth.get_profile(user) if user else {}
    except Exception:  # noqa: BLE001
        profile = {}
    lowered = (text or "").lower()
    for key in ("first_name", "last_name", "preferred_name", "display_name"):
        name = " ".join(str(profile.get(key) or "").split())
        if len(name) >= 3 and re.search(r"(?<!\w)" + re.escape(name.lower()) + r"(?!\w)", lowered):
            return "your name"
    return None


def _whole(content: str, layout: Optional[Dict[str, Any]]) -> str:
    regions = page_layout.regions(layout)
    return (content or "") + ("\n\n" + "\n\n".join(regions) if regions else "")


def _check_everyone(auth, user: str, name: str, content: str, layout, description: str = "") -> None:
    found = personal_details(auth, user, "\n".join((name, description or "", _whole(content, layout))))
    if found:
        raise TemplateRefused(f"A template for everyone can't hold personal details, and this one has {found}. "
                              "Make it a field instead, such as {{Email}}.")


def _version(db, t, by_id: Optional[str]) -> None:
    from core.database import DocumentTemplateVersion
    db.add(DocumentTemplateVersion(id=uuid.uuid4().hex, template_id=t.id, version=t.version or 1,
                                   name=t.name, content=t.content or "", layout=t.layout, locked=t.locked,
                                   saved_by_id=by_id, saved_at=_now()))


def keep_version(db, auth, user: Optional[str], t, *, new: bool) -> None:
    """Number this save and keep it: version 1 for a new template, one more
    for a changed one."""
    t.version = 1 if new else (t.version or 1) + 1
    db.flush()
    _version(db, t, _aid(auth, user))


def _audit(db, auth, user: str, action: str, t, detail: Dict[str, Any]) -> None:
    group = t.group_id if (t.scope or "") == "group" else None
    access._after_commit(db, {
        "action": action, "actor": user, "actor_id": _aid(auth, user),
        "group_id": group, "group": group_names(db, [group]).get(group or "") if group else None,
        "detail": {"template": t.id, "name": t.name[:80], "scope": t.scope or "personal",
                   "version": t.version or 1, **detail}})


def publish(db, auth, user: str, source, body: Any) -> Any:
    """A copy of the author's template for a group or for everyone. The
    author keeps theirs."""
    from core.database import DocumentTemplate
    body = body if isinstance(body, dict) else {}
    scope = str(body.get("scope") or "").strip().lower()
    group_id = str(body.get("group") or "").strip()[:64] or None
    if scope not in ("group", "everyone"):
        raise TemplateRefused("Publish to one of your groups or to everyone.")
    if scope == "everyone":
        group_id = None
    elif not group_id:
        raise TemplateRefused("Pick the group to publish to.")
    if not may_publish(db, auth, user, scope, group_id):
        if scope == "group" and not brand_kits.may_read(db, auth, user, group_id):
            raise TemplateRefused("That isn't a group you're in.", 404)
        raise TemplateRefused("Only the group's owners and managers publish to it." if scope == "group" else
                              "Only an admin, or someone allowed to publish templates, publishes for everyone.", 403)
    try:
        locked = page_layout.clean_parts(body.get("locked"))
    except page_layout.LayoutError as e:
        raise TemplateRefused(str(e))
    layout = page_layout.loads(source.layout)
    if scope == "everyone":
        _check_everyone(auth, user, source.name, source.content or "", layout, source.description or "")
    query = db.query(DocumentTemplate).filter(DocumentTemplate.withdrawn_at.is_(None),
                                              DocumentTemplate.scope == scope)
    query = query.filter(DocumentTemplate.group_id == group_id) if group_id else query
    if any(dt.same_name(o.name, source.name) for o in query.all()):
        where = "the group" if scope == "group" else "everyone"
        raise TemplateRefused(f"{where[0].upper() + where[1:]} already has a template called “{source.name}”. "
                              "Rename yours, or change theirs.", 409)
    t = DocumentTemplate(id=str(uuid.uuid4()), owner=None, owner_id=None, scope=scope, group_id=group_id,
                         source_id=source.id, published_by_id=_aid(auth, user), name=source.name,
                         description=source.description, language=source.language, content=source.content,
                         layout=source.layout, locked=json.dumps(locked) if locked else None, use_count=0)
    db.add(t)
    keep_version(db, auth, user, t, new=True)
    _audit(db, auth, user, "template_publish", t, {"source": source.id, "locked": locked})
    return t


def change(db, auth, user: str, t, *, name: Any = None, content: Any = None, description: Any = None,
           language: Any = None, layout: Any = "keep", locked: Any = "keep") -> Any:
    """A new version of a template someone may change."""
    from core.database import DocumentTemplate
    try:
        new_name = dt.clean_name(name) if name is not None else t.name
        new_content = dt.clean_content(content) if content is not None else (t.content or "")
        new_layout = page_layout.loads(t.layout) if layout == "keep" else page_layout.clean(layout)
        new_locked = locked_of(t) if locked == "keep" else page_layout.clean_parts(locked)
        dt.fields_in(_whole(new_content, new_layout))
    except (dt.TemplateError, page_layout.LayoutError) as e:
        raise TemplateRefused(str(e))
    scope = t.scope or "personal"
    if new_locked and scope == "personal":
        raise TemplateRefused("Only a template published to a group or to everyone locks parts of the page.")
    if scope == "everyone":
        _check_everyone(auth, user, new_name, new_content, new_layout,
                        t.description if description is None else str(description))
    if not dt.same_name(new_name, t.name):
        query = db.query(DocumentTemplate).filter(DocumentTemplate.id != t.id,
                                                  DocumentTemplate.withdrawn_at.is_(None))
        if scope == "personal":
            from src.owner_ids import owned
            query = query.filter(owned(DocumentTemplate, t.owner), DocumentTemplate.scope == "personal")
        else:
            query = query.filter(DocumentTemplate.scope == scope)
            if t.group_id:
                query = query.filter(DocumentTemplate.group_id == t.group_id)
        if any(dt.same_name(o.name, new_name) for o in query.all()):
            raise TemplateRefused(f"There is already a template called “{new_name}” here.", 409)
    was_locked = locked_of(t)
    t.name, t.content = new_name, new_content
    t.layout = page_layout.dumps(new_layout)
    if description is not None:
        t.description = dt.clean_description(description)
    if language is not None:
        t.language = (str(language) or "markdown")[:40]
    t.locked = json.dumps(new_locked) if new_locked else None
    keep_version(db, auth, user, t, new=False)
    if scope != "personal":
        _audit(db, auth, user, "template_change", t, {})
        if was_locked != new_locked:
            _audit(db, auth, user, "template_lock", t, {"from": was_locked, "to": new_locked})
    return t


def withdraw(db, auth, user: str, t) -> None:
    """A published template stops being offered. It is kept, withdrawn, with
    its versions, for the documents made from it and for the record."""
    if (t.scope or "personal") == "personal":
        raise TemplateRefused("Delete your own template instead.")
    t.withdrawn_at = _now()
    _audit(db, auth, user, "template_withdraw", t, {})


def copy_to_mine(db, auth, user: str, t) -> Any:
    """The template as this person's own, unlocked, under a name they don't
    have yet."""
    from core.database import DocumentTemplate
    from src.owner_ids import owned
    taken = [o.name for o in db.query(DocumentTemplate).filter(owned(DocumentTemplate, user)).all()]
    name, n = t.name, 2
    while any(dt.same_name(o, name) for o in taken):
        suffix = f" ({n})"
        name, n = t.name[:dt.MAX_NAME - len(suffix)] + suffix, n + 1
    mine = DocumentTemplate(id=str(uuid.uuid4()), owner=user, scope="personal", name=name,
                            description=t.description, language=t.language, content=t.content or "",
                            layout=t.layout, source_id=t.id, use_count=0)
    db.add(mine)
    keep_version(db, auth, user, mine, new=True)
    return mine


def versions(db, auth, t) -> List[Dict[str, Any]]:
    from core.database import DocumentTemplateVersion
    rows = (db.query(DocumentTemplateVersion).filter(DocumentTemplateVersion.template_id == t.id)
            .order_by(DocumentTemplateVersion.version.desc()).limit(100).all())
    return [{"version": r.version, "name": r.name,
             "saved_by": (auth.username_for_id(r.saved_by_id) or FORMER_MEMBER) if r.saved_by_id else None,
             "saved_at": r.saved_at.isoformat() if r.saved_at else None} for r in rows]
