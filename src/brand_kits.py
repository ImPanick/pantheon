# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2559` · A group's, or the install's, look for letterheads.

Team collaboration plan, phase 6b (the owner, 2026-12-11: *"A user (or group)
should be able to create templates as well for themselves or their group, or
organization to use as a whole… Be it invoice templates, letterheads etc.."*).
A letterhead is the same logo, name, address, colours and fonts on every
copy. A brand kit keeps them once (`core.database.BrandKit`): one for the
install (`group_id` NULL) and one for each group that wants one.

* **who keeps it.** The install's kit: an admin, or anyone with the
  `can_publish_templates` privilege. A group's kit: that group's owners and
  managers; an admin who is not in the group adds themselves first, as
  `src.groups` lets them, so every change is made as a member and the auth
  map's rule C has no further admin question to count. Anyone it is for reads it: every account for the
  install's, the group's members for a group's.
* **the logo** is an upload, owned by whoever uploaded it. The kit shares it
  with the people it is for through one grant of kind `file`
  (`src.access`): to the group, or to everyone here (principal `install`).
  A new logo takes the old grant back. So the picture opens for exactly the
  people who can use the kit, and the access review lists it. An upload is
  erased with its uploader's account: the kit then shows no logo until
  someone uploads another.
* **in a template**, `{{brand.logo}}`, `{{brand.name}}` and
  `{{brand.address}}` are filled from the kit the copy is made with
  (`src.document_templates`), and the kit's fonts and colours go into the
  copy's page as `style` (`src.page_layout`).

Every change is a row of the access audit (control C33).
"""
from __future__ import annotations

import json
import uuid
from typing import Any, Dict, Optional

from src import access, page_layout

MAX_NAME = 120
MAX_ADDRESS = 500
MAX_ADDRESS_LINES = 8
#: A logo is a picture a page can show and Word can embed. Not SVG: it can
#: carry script, and Word export cannot draw it.
LOGO_TYPES = {"image/png", "image/jpeg", "image/webp", "image/gif"}
_LOGO_EXT = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
             ".gif": "image/gif"}


class KitRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _now():
    from core.database import utcnow_naive
    return utcnow_naive()


def _member_role(db, group_id: str, account_id: Optional[str]) -> Optional[str]:
    from core.database import Group, GroupMember
    if not account_id or not group_id:
        return None
    row = (db.query(GroupMember.role).join(Group, Group.id == GroupMember.group_id)
           .filter(GroupMember.group_id == group_id, GroupMember.account_id == account_id,
                   GroupMember.left_at.is_(None), Group.archived_at.is_(None)).first())
    return row[0] if row else None


def may_publish_everyone(auth, user: Optional[str]) -> bool:
    """Admins, and anyone given `can_publish_templates`. An admin's privileges
    hold every `can_*` key (`B532`), so one question answers both."""
    if not user:
        return False
    try:
        return bool(auth.get_privileges(user).get("can_publish_templates"))
    except Exception:  # noqa: BLE001 — no privileges read is no
        return False


def may_run_group(db, auth, user: Optional[str], group_id: Optional[str]) -> bool:
    """The group's owners and managers."""
    if not user or not group_id:
        return False
    return _member_role(db, group_id, auth.account_id(user)) in ("owner", "manager")


def may_read(db, auth, user: Optional[str], group_id: Optional[str]) -> bool:
    if not user:
        return False
    if group_id is None:
        return True
    return _member_role(db, group_id, auth.account_id(user)) is not None


def may_edit(db, auth, user: Optional[str], group_id: Optional[str]) -> bool:
    return may_publish_everyone(auth, user) if group_id is None else may_run_group(db, auth, user, group_id)


def kit_for(db, group_id: Optional[str]):
    from core.database import BrandKit
    q = db.query(BrandKit)
    return (q.filter(BrandKit.group_id.is_(None)) if group_id is None
            else q.filter(BrandKit.group_id == group_id)).first()


def _json(raw: Optional[str]) -> Dict[str, Any]:
    try:
        value = json.loads(raw) if raw else {}
    except ValueError:
        return {}
    return value if isinstance(value, dict) else {}


def public(db, auth, row, user: Optional[str] = None) -> Dict[str, Any]:
    from core.database import Group
    group_name = None
    if row.group_id:
        g = db.query(Group.name).filter(Group.id == row.group_id).first()
        group_name = g[0] if g else None
    return {"id": row.id, "group": row.group_id, "group_name": group_name,
            "name": row.name or "", "logo": row.logo or None,
            "colors": _json(row.colors), "fonts": _json(row.fonts), "address": row.address or "",
            "updated_by": auth.username_for_id(row.updated_by_id) if row.updated_by_id else None,
            "updated_at": row.updated_at.isoformat() if row.updated_at else None,
            "editable": may_edit(db, auth, user, row.group_id) if user else False}


def readable(db, auth, user: str) -> Dict[str, Any]:
    """The kits this person can use: the install's and their groups'."""
    from core.database import BrandKit
    from src.groups import groups_of
    mine = groups_of(auth.account_id(user))
    rows = db.query(BrandKit).filter(
        (BrandKit.group_id.is_(None)) | (BrandKit.group_id.in_(mine or [""]))).all()
    rows.sort(key=lambda r: (r.group_id is not None, (r.name or "").lower()))
    return {"kits": [public(db, auth, r, user) for r in rows],
            "everyone_editable": may_publish_everyone(auth, user)}


def _clean_text(raw: Any, limit: int, what: str) -> str:
    text = " ".join(str(raw or "").split())
    if len(text) > limit:
        raise KitRefused(f"Keep the {what} to {limit} characters.")
    return text


def _clean_address(raw: Any) -> str:
    lines = [" ".join(line.split()) for line in str(raw or "").replace("\r\n", "\n").split("\n")]
    lines = [line for line in lines if line]
    if len(lines) > MAX_ADDRESS_LINES:
        raise KitRefused(f"Keep the address to {MAX_ADDRESS_LINES} lines.")
    text = "\n".join(lines)
    if len(text) > MAX_ADDRESS:
        raise KitRefused(f"Keep the address to {MAX_ADDRESS} characters.")
    return text


def _clean_look(body: Dict[str, Any]) -> tuple:
    colors = body.get("colors") if isinstance(body.get("colors"), dict) else {}
    fonts = body.get("fonts") if isinstance(body.get("fonts"), dict) else {}
    try:
        style = page_layout.clean_style({"color": colors.get("primary"), "accent": colors.get("accent"),
                                         "font": fonts.get("body"), "heading_font": fonts.get("heading")})
    except page_layout.LayoutError as e:
        raise KitRefused(str(e))
    out_colors = {k: style[s] for k, s in (("primary", "color"), ("accent", "accent")) if s in style}
    out_fonts = {k: style[s] for k, s in (("body", "font"), ("heading", "heading_font")) if s in style}
    return out_colors, out_fonts


def _logo_type(info: Dict[str, Any]) -> Optional[str]:
    mime = str(info.get("mime") or "").lower()
    if mime in LOGO_TYPES:
        return mime
    name = str(info.get("name") or "").lower()
    ext = name[name.rfind("."):] if "." in name else ""
    return _LOGO_EXT.get(ext)


def _logo_grant(db, row):
    if not row.logo or not row.logo_owner_id:
        return None
    kind, pid = ("group", row.group_id) if row.group_id else ("install", access.EVERYONE)
    return next((g for g in access.on(db, "file", row.logo, owner_id=row.logo_owner_id)
                 if g.principal_kind == kind and g.principal_id == pid), None)


def save(db, auth, user: str, group_id: Optional[str], body: Any, upload_handler: Any = None) -> Dict[str, Any]:
    """Set a kit's name, logo, colours, fonts and address. The caller is
    checked here; the session is committed by the caller."""
    from core.database import BrandKit
    if not may_edit(db, auth, user, group_id):
        if group_id is None:
            raise KitRefused("Only an admin, or someone allowed to publish templates, keeps this install's brand kit.", 403)
        if may_read(db, auth, user, group_id):
            raise KitRefused("Only the group's owners and managers keep its brand kit.", 403)
        raise KitRefused("No such group.", 404)
    body = body if isinstance(body, dict) else {}
    name = _clean_text(body.get("name"), MAX_NAME, "name")
    address = _clean_address(body.get("address"))
    colors, fonts = _clean_look(body)
    row = kit_for(db, group_id)
    if row is None:
        row = BrandKit(id=uuid.uuid4().hex, group_id=group_id)
        db.add(row)
    logo = str(body.get("logo") or "").strip() or None
    if logo != (row.logo or None):
        logo_owner_id = None
        if logo:
            if upload_handler is None or not upload_handler.validate_upload_id(logo):
                raise KitRefused("That logo could not be found.")
            info = None
            try:
                info = upload_handler.reserve_upload(logo, owner=user, auth_manager=auth)
            except Exception:  # noqa: BLE001
                info = None
            if not info:
                raise KitRefused("Upload the logo yourself, then pick it.", 404)
            if not _logo_type(info):
                raise KitRefused("A logo is a PNG, JPEG, WebP or GIF picture.")
            logo_owner_id = auth.account_id(user)
        old = _logo_grant(db, row)
        if old is not None:
            access.take_back(db, old, by=user, auth=auth)
        row.logo, row.logo_owner_id = logo, logo_owner_id
        if logo and logo_owner_id:
            kind, pid = ("group", group_id) if group_id else ("install", access.EVERYONE)
            try:
                access.give(db, kind="file", ref=logo, owner_id=logo_owner_id, principal_id=pid, role="viewer",
                            by=user, label=f"Brand kit logo{(': ' + name) if name else ''}",
                            principal_kind=kind, auth=auth)
            except access.GrantRefused as e:
                raise KitRefused(e.sentence, e.status)
    row.name, row.address = name, address
    row.colors = json.dumps(colors, sort_keys=True) if colors else None
    row.fonts = json.dumps(fonts, sort_keys=True) if fonts else None
    row.updated_by_id = auth.account_id(user)
    row.updated_at = _now()
    db.flush()
    access._after_commit(db, {
        "action": "brand_kit_change", "actor": user, "actor_id": auth.account_id(user),
        "group_id": group_id, "group": public(db, auth, row)["group_name"] if group_id else None,
        "detail": {"kit": row.id, "scope": "group" if group_id else "everyone",
                   "logo": bool(row.logo), "name": name[:80]}})
    return public(db, auth, row, user)


# ── what a template's copy takes from a kit ─────────────────────────────────

def built(row) -> Dict[str, str]:
    """`{{brand.logo}}`, `{{brand.name}}` and `{{brand.address}}` for
    `document_templates.fill`. The address keeps its lines (Markdown's hard
    break), and the logo is a picture of the upload."""
    if row is None:
        return {}
    name = row.name or ""
    alt = name.replace("[", "").replace("]", "") or "Logo"
    return {"brand.logo": f"![{alt}](/api/upload/{row.logo})" if row.logo else "",
            "brand.name": name,
            "brand.address": "  \n".join((row.address or "").split("\n"))}


def style(row) -> Dict[str, str]:
    """The kit's fonts and colours as a page's `style` (`src.page_layout`)."""
    if row is None:
        return {}
    colors, fonts = _json(row.colors), _json(row.fonts)
    out = {"color": colors.get("primary"), "accent": colors.get("accent"),
           "font": fonts.get("body"), "heading_font": fonts.get("heading")}
    return {k: v for k, v in out.items() if v}


def reaches_file(db, auth, user: Optional[str], upload_id: str, file_owner: Optional[str]) -> bool:
    """Whether a grant of kind `file` lets this person open someone else's
    upload (a brand kit's logo): the download route's second question."""
    if not user or not file_owner or not upload_id:
        return False
    return access.resolve(db, auth.account_id(user), "file", upload_id,
                          owner_id=auth.account_id(file_owner)) is not None


def file_shared_with(auth, user: Optional[str], upload_id: str, file_owner: Optional[str]) -> bool:
    """`reaches_file` with its own session, for the download route."""
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        return reaches_file(db, auth, user, upload_id, file_owner)
    except Exception:  # noqa: BLE001 — no answer is no
        return False
    finally:
        db.close()


def reserve_for_copy(upload_handler: Any, auth: Any, user: Optional[str], text: Any) -> Optional[str]:
    """Reserve each upload a copy's words show, as `reserve_upload_references`
    does, except that a picture shared with this person through a `file`
    grant (a kit's logo) is reserved for its owner. Answers the first id that
    is neither theirs nor shared with them, else None."""
    from src.upload_handler import extract_internal_upload_ids
    if upload_handler is None:
        return None
    for upload_id in sorted(extract_internal_upload_ids(text)):
        try:
            if upload_handler.reserve_upload(upload_id, owner=user, allow_admin=False):
                continue
        except Exception:  # noqa: BLE001
            pass
        if auth is None:
            return upload_id
        try:
            index = upload_handler._load_upload_index()
        except Exception:  # noqa: BLE001 — a store that can't list its files shares none
            return upload_id
        info = next((fi for fi in index.values()
                     if isinstance(fi, dict) and fi.get("id") == upload_id), None)
        owner = info.get("owner") if info else None
        if not file_shared_with(auth, user, upload_id, owner):
            return upload_id
        try:
            if not upload_handler.reserve_upload(upload_id, owner=owner, allow_admin=False):
                return upload_id
        except Exception:  # noqa: BLE001
            return upload_id
    return None


def kits_for_fill(db, template) -> Optional[Any]:
    """The kit a template's copy is made with: its group's for a group's
    template, the install's otherwise."""
    if getattr(template, "scope", "personal") == "group" and template.group_id:
        return kit_for(db, template.group_id) or kit_for(db, None)
    return kit_for(db, None)
