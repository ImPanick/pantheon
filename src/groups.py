# SPDX-License-Identifier: AGPL-3.0-or-later
"""Groups of people (`B2553`).

Team collaboration plan, phase 2 (the owner, 2026-12-11: *"Team collaboration
is going to be imperative"*). A group is a named set of people who work
together; later phases share boards, documents, templates, chats and code with
a whole group at once. People get "Groups"; agent "Teams" (`src/agents/teams`)
keep their name.

* **Who makes one**: an admin, or anyone whose role or own switches give them
  `can_create_groups`. The maker is its first owner.
* **Roles in a group**: owner (renames, archives, sets roles), manager (adds
  and removes members) and member. Only an owner or an admin makes someone an
  owner or a manager, and a group always keeps an owner while anyone is in it.
* **Membership by account id**: a member is their permanent account id, so a
  rename keeps them in. Someone who leaves keeps their row with `left_at`, so
  the group page shows their name grayed; an account that is deleted shows as
  "Former member". Nothing anyone wrote is removed either way.
* **Outsiders**: a group is visible only to its members and admins; to anyone
  else it does not exist (404), so its name says nothing to them.
* **Audit**: every create, rename, archive, restore, join, leave, removal and
  role change is a row of the hash-chained access audit (`src/events`,
  `record_access_audit`, control C33).

Group budgets (`B2556`, phase 5) arrived with the first thing a group spends
on together, a board's goals: an admin sets a group's monthly budget on paid
models here, and the group page shows its owners, managers and admins the
month's spend by person (`src/group_budget.py`).
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

ROLES = ("owner", "manager", "member")
ROLE_WORDS = {"owner": "Owner", "manager": "Manager", "member": "Member"}
FORMER_MEMBER = "Former member"
NAME_MAX = 80
DESCRIPTION_MAX = 1000


class GroupRefused(Exception):
    """A change refused, with the HTTP status and the sentence to show."""

    def __init__(self, status: int, sentence: str):
        super().__init__(sentence)
        self.status = status
        self.sentence = sentence


def _db():
    from core.database import SessionLocal
    return SessionLocal()


def _rank(role: str) -> int:
    return ROLES.index(role) if role in ROLES else len(ROLES)


def _audit(action: str, auth, actor: str, group, *, subject: Optional[str] = None,
           subject_id: Optional[str] = None, detail: Optional[Dict[str, Any]] = None) -> None:
    from src.events import record_access_audit
    record_access_audit(action, actor=actor, actor_id=auth.account_id(actor),
                        subject=subject, subject_id=subject_id,
                        group_id=group.id, group=group.name, detail=detail)


def _clean_name(raw: Any) -> str:
    name = " ".join(str(raw or "").split())
    if not name:
        raise GroupRefused(400, "A group needs a name.")
    if len(name) > NAME_MAX:
        raise GroupRefused(400, f"A group's name is at most {NAME_MAX} characters.")
    return name


def _clean_description(raw: Any) -> Optional[str]:
    text = str(raw or "").strip()
    if len(text) > DESCRIPTION_MAX:
        raise GroupRefused(400, f"A group's description is at most {DESCRIPTION_MAX} characters.")
    return text or None


def may_create(auth, user: str) -> bool:
    """Anyone whose privileges say `can_create_groups`. An admin's privileges
    grant every `can_*` key (`B532`), so admins are among them without a
    separate admin question here (the auth map's rule C)."""
    if not user:
        return False
    try:
        return bool(auth.get_privileges(user).get("can_create_groups"))
    except Exception:  # noqa: BLE001 — no privileges read is no
        return False


def _membership(db, group_id: str, account_id: Optional[str]):
    from core.database import GroupMember
    if not account_id:
        return None
    return (db.query(GroupMember)
            .filter(GroupMember.group_id == group_id, GroupMember.account_id == account_id,
                    GroupMember.left_at.is_(None)).first())


def _current(db, group_id: str):
    from core.database import GroupMember
    return (db.query(GroupMember)
            .filter(GroupMember.group_id == group_id, GroupMember.left_at.is_(None)).all())


def _group_for(db, auth, user: str, group_id: str, as_admin: bool = False):
    """The group and the asker's place in it; 404 to anyone who is neither a
    member nor an admin, so a group says nothing to outsiders. `as_admin` is
    the route's answer from `require_admin`; nothing here asks it again."""
    from core.database import Group
    group = db.query(Group).filter(Group.id == str(group_id or "")).first()
    is_admin = bool(as_admin)
    mine = _membership(db, group.id, auth.account_id(user)) if group else None
    if group is None or (mine is None and not is_admin):
        raise GroupRefused(404, "No such group.")
    return group, mine, is_admin


def _name_taken(db, name: str, *, but: Optional[str] = None) -> bool:
    from sqlalchemy import func
    from core.database import Group
    q = db.query(Group.id).filter(func.lower(Group.name) == name.lower(), Group.archived_at.is_(None))
    if but:
        q = q.filter(Group.id != but)
    return q.first() is not None


def create(auth, user: str, name: Any, description: Any = None) -> Dict[str, Any]:
    """Make a group with *user* as its owner."""
    from core.database import Group, GroupMember
    if not may_create(auth, user):
        raise GroupRefused(403, "An admin has to let you make groups.")
    name = _clean_name(name)
    description = _clean_description(description)
    me = auth.account_id(user)
    if not me:
        raise GroupRefused(400, "Your account has no id yet. Sign out and in again.")
    db = _db()
    try:
        if _name_taken(db, name):
            raise GroupRefused(409, f"There is already a group called {name}.")
        group = Group(name=name, description=description, created_by_id=me)
        db.add(group)
        db.flush()
        db.add(GroupMember(group_id=group.id, account_id=me, role="owner", added_by_id=me))
        db.commit()
        _audit("group_create", auth, user, group, subject=user, subject_id=me,
               detail={"role": "owner"})
        return view(auth, user, group.id)
    finally:
        db.close()


def update(auth, user: str, group_id: str, *, name: Any = None, description: Any = None,
           archived: Optional[bool] = None, budget_tokens: Any = "unset",
           as_admin: bool = False) -> Dict[str, Any]:
    """Rename, describe, archive or restore: owners and admins. Set the
    monthly budget (`B2556`): admins only, since it is the install's money;
    `None` takes the group's cap off."""
    from core.database import utcnow_naive
    db = _db()
    try:
        group, mine, is_admin = _group_for(db, auth, user, group_id, as_admin)
        if budget_tokens != "unset" and not is_admin:
            raise GroupRefused(403, "Only an admin sets a group's budget.")
        if not is_admin and (mine is None or mine.role != "owner"):
            raise GroupRefused(403, "Only the group's owners can change it.")
        as_admin = is_admin and (mine is None or mine.role != "owner")
        events = []
        if budget_tokens != "unset":
            from src import group_budget
            try:
                new_budget = group_budget.check_budget(budget_tokens)
            except group_budget.BudgetRefused as e:
                raise GroupRefused(400, e.sentence)
            if new_budget != group.budget_tokens:
                events.append(("group_budget", {"from": group.budget_tokens, "to": new_budget}))
                group.budget_tokens = new_budget
        if name is not None:
            new = _clean_name(name)
            if new != group.name:
                if group.archived_at is None and _name_taken(db, new, but=group.id):
                    raise GroupRefused(409, f"There is already a group called {new}.")
                events.append(("group_rename", {"from": group.name, "to": new}))
                group.name = new
        if description is not None:
            group.description = _clean_description(description)
        if archived is not None and bool(archived) != (group.archived_at is not None):
            if archived:
                group.archived_at = utcnow_naive()
                events.append(("group_archive", {}))
            else:
                if _name_taken(db, group.name, but=group.id):
                    raise GroupRefused(409, f"There is already a group called {group.name}. "
                                            "Rename one of them first.")
                group.archived_at = None
                events.append(("group_restore", {}))
        db.commit()
        for action, detail in events:
            _audit(action, auth, user, group, detail={**detail, **({"as_admin": True} if as_admin else {})})
        return view(auth, user, group.id)
    finally:
        db.close()


def add_member(auth, user: str, group_id: str, username: str, role: str = "member", *,
               as_admin: bool = False) -> Dict[str, Any]:
    """Add a person. Managers and above; only owners and admins add owners or
    managers. Someone who left comes back with their old row reopened."""
    from core.database import GroupMember, utcnow_naive
    role = role if role in ROLES else None
    if role is None:
        raise GroupRefused(400, "A group role is owner, manager or member.")
    db = _db()
    try:
        group, mine, is_admin = _group_for(db, auth, user, group_id, as_admin)
        if group.archived_at is not None:
            raise GroupRefused(409, "This group is archived. Restore it to add people.")
        my_role = "owner" if is_admin else (mine.role if mine else None)
        if _rank(my_role) > _rank("manager"):
            raise GroupRefused(403, "Only the group's owners and managers can add people.")
        if role != "member" and my_role != "owner":
            raise GroupRefused(403, "Only the group's owners can add an owner or a manager.")
        name = (username or "").strip().lower()
        their_id = auth.account_id(name)
        if not their_id:
            raise GroupRefused(404, f"There is no account called {name[:40] or 'that'}.")
        if _membership(db, group.id, their_id):
            raise GroupRefused(409, f"{name} is already in this group.")
        row = (db.query(GroupMember)
               .filter(GroupMember.group_id == group.id, GroupMember.account_id == their_id).first())
        me = auth.account_id(user)
        if row is None:
            db.add(GroupMember(group_id=group.id, account_id=their_id, role=role, added_by_id=me))
        else:
            row.role, row.left_at, row.joined_at, row.added_by_id = role, None, utcnow_naive(), me
        db.commit()
        _audit("group_join", auth, user, group, subject=name, subject_id=their_id,
               detail={"role": role, **({"as_admin": True} if is_admin and mine is None else {})})
        return view(auth, user, group.id)
    finally:
        db.close()


def set_role(auth, user: str, group_id: str, username: str, role: str, *,
             as_admin: bool = False) -> Dict[str, Any]:
    """Change a member's role. Owners and admins; a group keeps an owner."""
    if role not in ROLES:
        raise GroupRefused(400, "A group role is owner, manager or member.")
    db = _db()
    try:
        group, mine, is_admin = _group_for(db, auth, user, group_id, as_admin)
        if not is_admin and (mine is None or mine.role != "owner"):
            raise GroupRefused(403, "Only the group's owners can change someone's role.")
        name = (username or "").strip().lower()
        row = _membership(db, group.id, auth.account_id(name))
        if row is None:
            raise GroupRefused(404, f"{name[:40] or 'That person'} is not in this group.")
        if row.role == role:
            return view(auth, user, group.id)
        if row.role == "owner" and role != "owner" and _owners(db, group.id) == 1:
            raise GroupRefused(409, "A group needs an owner. Make someone else an owner first.")
        was, row.role = row.role, role
        db.commit()
        _audit("group_role", auth, user, group, subject=name, subject_id=row.account_id,
               detail={"from": was, "to": role, **({"as_admin": True} if is_admin and mine is None else {})})
        return view(auth, user, group.id)
    finally:
        db.close()


def _owners(db, group_id: str) -> int:
    return sum(1 for m in _current(db, group_id) if m.role == "owner")


def remove_member(auth, user: str, group_id: str, username: str, *,
                  as_admin: bool = False) -> Dict[str, Any]:
    """Take someone out, or leave. Anyone may leave; managers remove members;
    owners and admins remove anyone. The last owner can't go while others
    stay; a group its last member leaves is archived."""
    from core.database import utcnow_naive
    db = _db()
    try:
        group, mine, is_admin = _group_for(db, auth, user, group_id, as_admin)
        name = (username or "").strip().lower()
        their_id = auth.account_id(name)
        row = _membership(db, group.id, their_id)
        if row is None:
            raise GroupRefused(404, f"{name[:40] or 'That person'} is not in this group.")
        leaving = mine is not None and row.id == mine.id
        my_role = "owner" if is_admin else (mine.role if mine else None)
        if not leaving:
            if _rank(my_role) > _rank("manager"):
                raise GroupRefused(403, "Only the group's owners and managers can take people out.")
            if row.role != "member" and my_role != "owner":
                raise GroupRefused(403, "Only the group's owners can take out an owner or a manager.")
        others = [m for m in _current(db, group.id) if m.id != row.id]
        if row.role == "owner" and others and not any(m.role == "owner" for m in others):
            raise GroupRefused(409, "A group needs an owner. Make someone else an owner first.")
        row.left_at = utcnow_naive()
        archived = False
        if not others and group.archived_at is None:
            group.archived_at = utcnow_naive()
            archived = True
        db.commit()
        _audit("group_leave" if leaving else "group_remove", auth, user, group,
               subject=name, subject_id=their_id,
               detail={"role": row.role, **({"as_admin": True} if is_admin and mine is None and not leaving else {})})
        if archived:
            _audit("group_archive", auth, user, group, detail={"why": "empty"})
        return view(auth, user, group.id, as_admin=as_admin) if (is_admin or not leaving) else {"left": True, "id": group.id}
    finally:
        db.close()


def _person(auth, account_id: str) -> Dict[str, Any]:
    """A member as a group page shows them: their name now, or "Former member"
    once their account is gone."""
    name = auth.username_for_id(account_id)
    if not name:
        return {"username": None, "display_name": FORMER_MEMBER, "former": True}
    try:
        display = (auth.get_profile(name) or {}).get("display_name") or name
    except Exception:  # noqa: BLE001
        display = name
    return {"username": name, "display_name": display, "former": False}


def _summary(group, role: Optional[str], count: int) -> Dict[str, Any]:
    return {"id": group.id, "name": group.name, "description": group.description or "",
            "archived": group.archived_at is not None, "my_role": role, "members": count,
            "created_at": group.created_at.isoformat() + "Z" if group.created_at else None}


def view(auth, user: str, group_id: str, *, as_admin: bool = False) -> Dict[str, Any]:
    """A group page: the group, everyone in it now, and everyone who was."""
    from core.database import GroupMember
    db = _db()
    try:
        group, mine, is_admin = _group_for(db, auth, user, group_id, as_admin)
        rows = (db.query(GroupMember).filter(GroupMember.group_id == group.id)
                .order_by(GroupMember.joined_at.asc()).all())
        current, past = [], []
        for m in rows:
            entry = {**_person(auth, m.account_id), "role": m.role,
                     "joined_at": m.joined_at.isoformat() + "Z" if m.joined_at else None}
            if m.left_at is None:
                current.append(entry)
            else:
                past.append({**entry, "left_at": m.left_at.isoformat() + "Z"})
        current.sort(key=lambda p: (_rank(p["role"]), p["display_name"].lower()))
        out = _summary(group, mine.role if mine else None, len(current))
        may_manage = is_admin or (mine is not None and mine.role in ("owner", "manager"))
        out.update({"people": current, "past": past, "is_admin": is_admin, "me": user,
                    "may_manage": may_manage,
                    "may_edit": is_admin or (mine is not None and mine.role == "owner")})
        if may_manage:
            # `B2556`: the month's spend by person, to those who run the group.
            from src import group_budget
            out["budget"] = group_budget.summary(db, group, auth)
        return out
    finally:
        db.close()


def list_for(auth, user: str, *, everything: bool = False,
             as_admin: bool = False) -> List[Dict[str, Any]]:
    """The groups *user* is in, newest first; with *everything*, an admin's
    view of every group on the install."""
    from sqlalchemy import func
    from core.database import Group, GroupMember
    db = _db()
    try:
        counts = dict(db.query(GroupMember.group_id, func.count(GroupMember.id))
                      .filter(GroupMember.left_at.is_(None)).group_by(GroupMember.group_id).all())
        me = auth.account_id(user)
        mine = {m.group_id: m.role for m in db.query(GroupMember)
                .filter(GroupMember.account_id == (me or ""), GroupMember.left_at.is_(None)).all()}
        q = db.query(Group)
        if not (everything and as_admin):
            q = q.filter(Group.id.in_(list(mine) or [""]))
        groups = q.order_by(Group.archived_at.isnot(None), func.lower(Group.name)).all()
        return [_summary(g, mine.get(g.id), int(counts.get(g.id, 0))) for g in groups]
    finally:
        db.close()


def groups_of(account_id: Optional[str]) -> List[str]:
    """The ids of the unarchived groups this account is in now."""
    from core.database import Group, GroupMember
    if not account_id:
        return []
    db = _db()
    try:
        return [r[0] for r in db.query(GroupMember.group_id)
                .join(Group, Group.id == GroupMember.group_id)
                .filter(GroupMember.account_id == account_id, GroupMember.left_at.is_(None),
                        Group.archived_at.is_(None)).all()]
    finally:
        db.close()


def members_by_rank(group_id: Optional[str]) -> List[Tuple[str, str]]:
    """`B2675`. The `(account_id, role)` of everyone in an unarchived group now,
    owners first, then managers, then members, each by when they joined."""
    from core.database import Group, GroupMember
    if not group_id:
        return []
    db = _db()
    try:
        rows = (db.query(GroupMember.account_id, GroupMember.role, GroupMember.joined_at)
                .join(Group, Group.id == GroupMember.group_id)
                .filter(GroupMember.group_id == str(group_id), GroupMember.left_at.is_(None),
                        Group.archived_at.is_(None)).all())
    finally:
        db.close()
    rows.sort(key=lambda r: (_rank(r[1]), r[2] or datetime.max))
    return [(r[0], r[1]) for r in rows]


def role_of(account_id: Optional[str], group_id: Optional[str]) -> Optional[str]:
    """`B2675`. The account's role in an unarchived group now, or `None`."""
    return next((role for aid, role in members_by_rank(group_id) if aid == account_id), None)


def mates_of(account_id: Optional[str]) -> List[str]:
    """The account ids of everyone in an unarchived group with this account
    now, in one read."""
    from sqlalchemy.orm import aliased
    from core.database import Group, GroupMember
    if not account_id:
        return []
    mine, theirs = aliased(GroupMember), aliased(GroupMember)
    db = _db()
    try:
        rows = (db.query(theirs.account_id).distinct()
                .join(mine, mine.group_id == theirs.group_id)
                .join(Group, Group.id == theirs.group_id)
                .filter(mine.account_id == account_id, mine.left_at.is_(None),
                        theirs.left_at.is_(None), Group.archived_at.is_(None)).all())
        return [r[0] for r in rows]
    finally:
        db.close()


def share_a_group(a: Optional[str], b: Optional[str]) -> bool:
    """Whether two accounts are in an unarchived group together now."""
    if not a or not b:
        return False
    return a == b or b in mates_of(a)


def forget_account(account_id: Optional[str]) -> int:
    """An account was deleted: end its memberships. Where it was the only owner,
    the longest-standing manager (else member) becomes owner, so the group is
    never left unrun; a group with nobody left is archived. Its rows stay, so
    the group page shows "Former member". Returns how many it was in."""
    from core.database import Group, GroupMember, utcnow_naive
    if not account_id:
        return 0
    db = _db()
    try:
        rows = (db.query(GroupMember)
                .filter(GroupMember.account_id == account_id, GroupMember.left_at.is_(None)).all())
        now = utcnow_naive()
        handed = []
        for row in rows:
            row.left_at = now
            others = sorted(_current(db, row.group_id), key=lambda m: (_rank(m.role), m.joined_at or now))
            others = [m for m in others if m.id != row.id]
            group = db.query(Group).filter(Group.id == row.group_id).first()
            if not others:
                if group is not None and group.archived_at is None:
                    group.archived_at = now
            elif row.role == "owner" and not any(m.role == "owner" for m in others):
                others[0].role = "owner"
                handed.append((group, others[0].account_id))
        db.commit()
        for group, heir in handed:
            if group is not None:
                from src.events import record_access_audit
                record_access_audit("group_role", actor="system", subject_id=heir,
                                    subject=None, group_id=group.id, group=group.name,
                                    detail={"to": "owner", "why": "last owner's account deleted"})
        for row in rows:
            from src.events import record_access_audit
            record_access_audit("group_remove", actor="system", subject_id=account_id,
                                group_id=row.group_id, detail={"why": "account deleted"})
        return len(rows)
    except Exception as e:  # noqa: BLE001
        db.rollback()
        logger.warning("Ending group memberships for a deleted account failed: %s", type(e).__name__)
        return 0
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """Every group this account is or was in, for its data export."""
    from core.database import Group, GroupMember
    if not account_id:
        return []
    db = _db()
    try:
        out = []
        for m, g in (db.query(GroupMember, Group).join(Group, Group.id == GroupMember.group_id)
                     .filter(GroupMember.account_id == account_id).all()):
            out.append({"group_id": g.id, "group": g.name, "role": m.role,
                        "joined_at": m.joined_at.isoformat() if m.joined_at else None,
                        "left_at": m.left_at.isoformat() if m.left_at else None})
        return out
    finally:
        db.close()
