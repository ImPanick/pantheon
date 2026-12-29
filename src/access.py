# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2554` · Who may reach a shared thing, and as what — one table, one answer.

Team collaboration plan, phase 3 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). Pantheon had three ways to share: a board's
member list, the design studio's `design_shares` (designs and design systems)
and a note's share, which borrowed that table. Each answered "who may see
this" its own way, by username, one person at a time. This module is the one
answer every surface asks now:

* **one table**, `grants` (`core.database.Grant`). Every grant names its
  thing (`kind`, `ref`, `scope`), its owner and its principal by account id,
  never by name, so a rename moves nothing. A principal is a person or a
  group (`src.groups`);
* **one resolver**, `resolve`. The owner is `owner`; anyone else gets the
  highest role across a grant to them and a grant to every group they are in
  now. A revoked or expired grant counts for nothing. No grant is no role, and
  every surface answers no role with *not found*, the same answer as a thing
  that does not exist, so a stranger learns nothing (control C32);
* **every change is a row of the access audit** (`src.events`,
  `record_access_audit`, control C33): a grant, a new role, an expiry and a
  revocation, written once the change is committed, so the audit never says a
  grant was made that a rollback undid.

The roles, lowest first: `viewer` opens and reads it, `commenter` also
comments, `editor` also changes it, `manager` also shares it (a board's
"admin"). Each surface offers the roles it has words for and maps its own
names onto these (`src.design_access`, `src.note_access`,
`src.boards.service`).

**The move** (`move_old_shares`) runs at start once accounts are loaded. It
copies every old share into `grants`, keeping a share's id so a link to a
shared design still opens, then empties the old rows. Before it changes
anything it writes what it is about to move into a retired copy under
`data/retired/` (`B2453`); no copy, no move. `python -m src.access --restore`
puts every person-to-person grant back into the old rows, for running a build
from before this phase.
"""

from __future__ import annotations

import csv
import io
import json
import logging
import os
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

KINDS = ("design", "system", "note", "board", "document", "research", "workflow",
         # `B2559`, phase 6b: a person's document template shared with people
         # or groups, and an upload a brand kit shows (its logo), shared with
         # the kit's group or with everyone.
         "template", "file",
         # `B2561`, phase 7: a read-only copy of a chat; `B2562`, the chat
         # itself, to read as it goes or to send to.
         "snapshot", "chat",
         # `B2564`, phase 8: a Code project, to read or to edit.
         "project",
         # `B2567`, phase 9: an Apollo space shared with one group.
         "space")
ROLES = ("viewer", "commenter", "editor", "manager")
RANK = {"viewer": 1, "commenter": 2, "editor": 3, "manager": 4, "owner": 5}
#: `B2559`. "install" is everyone with an account here; its id is `EVERYONE`.
PRINCIPALS = ("account", "group", "install")
EVERYONE = "*"
KIND_WORDS = {"design": "design", "system": "design system", "note": "note", "board": "board",
              # `B2557`, phase 6: documents, research reports, and workflows
              # published to a group.
              "document": "document", "research": "research report", "workflow": "workflow",
              "template": "template", "file": "file", "snapshot": "chat",
              "chat": "chat", "project": "Code project",
              "space": "Apollo space"}    # `B2567`, phase 9: a space shared with a group
#: Where a share's notification opens the thing (`static/js/inbox.js` takes
#: only `#/…` links).
LINKS = {"board": "#/boards/{ref}", "document": "#/documents/{ref}", "research": "#/research/{ref}",
         "workflow": "#/workflows/published", "template": "#/documents",
         "snapshot": "#/chats/shared/{ref}", "chat": "#/chats/live/{ref}",
         "project": "#/code"}
#: A board called its manager an admin before this phase; the board still does.
BOARD_ROLE = {"admin": "manager"}


class GrantRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _now() -> datetime:
    from core.database import utcnow_naive
    return utcnow_naive()


def _auth(auth: Any = None):
    if auth is not None:
        return auth
    from src.auth_manager_access import shared_auth_manager
    return shared_auth_manager()


def name_of(account_id: Optional[str]) -> Optional[str]:
    """The account's name now, or None for no account (erased, or none)."""
    try:
        return _auth().username_for_id(account_id) if account_id else None
    except Exception:  # noqa: BLE001 — no account, no name
        return None


def live(query, model):
    from sqlalchemy import or_
    return query.filter(model.revoked_at.is_(None),
                        or_(model.expires_at.is_(None), model.expires_at > _now()))


def _reaching(model, account_id: str):
    """A filter: grants to this account, to a group they are in now, or to
    everyone here (`B2559`)."""
    from sqlalchemy import and_, or_
    from src.groups import groups_of
    direct = or_(and_(model.principal_kind == "account", model.principal_id == account_id),
                 model.principal_kind == "install")
    groups = groups_of(account_id)
    if not groups:
        return direct
    return or_(direct, and_(model.principal_kind == "group", model.principal_id.in_(groups)))


def _item(query, model, kind: str, ref: str, owner_id: str, scope: str = ""):
    return query.filter(model.kind == kind, model.ref == str(ref), model.owner_id == owner_id,
                        model.scope == (scope or ""))


# ── the one answer ──────────────────────────────────────────────────────────

def resolve(db, account_id: Optional[str], kind: str, ref: Any, *, owner_id: Optional[str],
            scope: str = "") -> Optional[str]:
    """The asker's role on one thing: `owner`, the highest live grant that
    reaches them, or None."""
    from core.database import Grant
    if not account_id or not owner_id:
        return None
    if account_id == owner_id:
        return "owner"
    rows = live(_item(db.query(Grant.role), Grant, kind, ref, owner_id, scope), Grant).filter(
        _reaching(Grant, account_id)).all()
    best = max((r[0] for r in rows), key=lambda role: RANK.get(role, 0), default=None)
    return best if best in ROLES else None


def grant_reaching(db, grant_id: Any, account_id: Optional[str], kinds: Iterable[str]):
    """The live grant with this id, if it reaches the asker; else None. A
    shared design is opened by its grant's id."""
    from core.database import Grant
    if not account_id or not grant_id:
        return None
    return live(db.query(Grant), Grant).filter(
        Grant.id == str(grant_id), Grant.kind.in_(list(kinds)), _reaching(Grant, account_id)).first()


def reaching(db, account_id: Optional[str], kinds: Iterable[str]) -> List[Any]:
    """Every live grant that reaches the asker, of these kinds: what is
    shared with them."""
    from core.database import Grant
    if not account_id:
        return []
    return (live(db.query(Grant), Grant)
            .filter(Grant.kind.in_(list(kinds)), _reaching(Grant, account_id))
            .order_by(Grant.label, Grant.created_at).all())


def on(db, kind: str, ref: Any, *, owner_id: Optional[str], scope: str = "") -> List[Any]:
    """The live grants on one thing, oldest first."""
    from core.database import Grant
    if not owner_id:
        return []
    return live(_item(db.query(Grant), Grant, kind, ref, owner_id, scope), Grant).order_by(
        Grant.created_at).all()


def counts(db, kind: str, owner_id: Optional[str]) -> Dict[str, int]:
    """How many live grants each of this owner's things of one kind has."""
    from sqlalchemy import func
    from core.database import Grant
    if not owner_id:
        return {}
    rows = (live(db.query(Grant.ref, func.count(Grant.id)), Grant)
            .filter(Grant.kind == kind, Grant.owner_id == owner_id).group_by(Grant.ref).all())
    return {ref: n for ref, n in rows}


# ── changes, each audited once it is committed ──────────────────────────────

def _after_commit(db, row: Dict[str, Any]) -> None:
    """Queue one access audit row; it is written when `db` commits and
    dropped when it rolls back."""
    from sqlalchemy import event
    queued = db.info.setdefault("access_audit", [])
    queued.append(row)
    if db.info.get("access_audit_hooked"):
        return
    db.info["access_audit_hooked"] = True

    def flush(session):
        rows, session.info["access_audit"] = session.info.get("access_audit", []), []
        from src.events import record_access_audit
        for r in rows:
            record_access_audit(**r)

    def drop(session):
        session.info["access_audit"] = []

    event.listen(db, "after_commit", flush)
    event.listen(db, "after_rollback", drop)


def _who(auth, principal_kind: str, principal_id: str) -> Optional[str]:
    if principal_kind == "account":
        return auth.username_for_id(principal_id)
    if principal_kind == "install":
        return "Everyone"
    from core.database import Group, SessionLocal
    s = SessionLocal()
    try:
        g = s.query(Group.name).filter(Group.id == principal_id).first()
        return g[0] if g else None
    finally:
        s.close()


def _audit(db, auth, action: str, row, *, by: Optional[str], detail: Dict[str, Any]) -> None:
    name = _who(auth, row.principal_kind, row.principal_id)
    group = row.principal_kind == "group"
    if row.principal_kind == "install":
        detail = {**detail, "to": "everyone"}
    _after_commit(db, {
        "action": action, "actor": by or "system", "actor_id": auth.account_id(by) if by else None,
        "subject": None if group else name, "subject_id": None if group else row.principal_id,
        "group_id": row.principal_id if group else None, "group": name if group else None,
        "detail": {"grant": row.id, "kind": row.kind, "item": row.label or row.ref,
                   "owner_id": row.owner_id, **detail}})


def give(db, *, kind: str, ref: Any, owner_id: str, principal_id: str, role: str,
         by: Optional[str], label: str = "", scope: str = "", principal_kind: str = "account",
         cap: int = 50, auth: Any = None):
    """Give a person (or a group) a role on a thing, or change the role they
    have. Adds the row; the caller commits."""
    from core.database import Grant
    auth = _auth(auth)
    if kind not in KINDS:
        raise GrantRefused(f"A {kind} can't be shared.")
    if role not in ROLES:
        raise GrantRefused("That isn't a role a share can have.")
    if principal_kind not in PRINCIPALS or not principal_id:
        raise GrantRefused("Share with a person or a group.")
    if principal_kind == "account" and principal_id == owner_id:
        raise GrantRefused("It is yours already.")
    live = on(db, kind, ref, owner_id=owner_id, scope=scope)
    row = next((g for g in live if g.principal_kind == principal_kind and g.principal_id == principal_id), None)
    if row is None:
        if len(live) >= cap:
            raise GrantRefused(f"One {KIND_WORDS[kind]} is shared with at most {cap} people.")
        row = Grant(id=uuid.uuid4().hex, kind=kind, ref=str(ref), scope=scope or "", owner_id=owner_id,
                    principal_kind=principal_kind, principal_id=principal_id, role=role,
                    label=(label or str(ref))[:200], granted_by_id=auth.account_id(by) if by else None)
        db.add(row)
        # Sessions here do not autoflush, so a second grant in the same
        # session would not find this row and would add a duplicate.
        db.flush()
        _audit(db, auth, "grant", row, by=by, detail={"role": role})
        _tell(db, auth, row, by)
        return row
    was = row.role
    row.label = (label or row.label or str(ref))[:200]
    if was != role:
        row.role = role
        row.updated_at = _now()
        _audit(db, auth, "grant_role", row, by=by, detail={"from": was, "to": role})
    return row


def _members_now(db, group_id: str) -> List[str]:
    """Whom a grant to this group reaches: nobody once it is archived, as
    `_reaching` answers each of them."""
    from core.database import Group, GroupMember
    return [r[0] for r in db.query(GroupMember.account_id).join(Group, Group.id == GroupMember.group_id).filter(
        GroupMember.group_id == group_id, GroupMember.left_at.is_(None), Group.archived_at.is_(None)).all()]


def _tell(db, auth, row, by: Optional[str]) -> None:
    """`B2555`. The person a thing was shared with, or each member of the
    group, finds it in their inbox once the share is committed."""
    from src import notifications
    if row.kind == "file" or row.principal_kind == "install":
        return   # `B2559`: a brand kit's logo is no news, and "everyone" is no inbox
    who = [row.principal_id] if row.principal_kind == "account" else _members_now(db, row.principal_id)
    what = KIND_WORDS.get(row.kind, row.kind)
    to = "you" if row.principal_kind == "account" else f"your group {_who(auth, 'group', row.principal_id) or ''}".strip()
    article = "an" if row.role[0] in "aeiou" else "a"
    said = (f"{by or 'Someone'} published the workflow {row.label} to {to}" if row.kind == "workflow"
            else f"{by or 'Someone'} shared the {what} {row.label} with {to} as {article} {row.role}")
    notifications.queue(db, who, kind="share", actor_id=auth.account_id(by) if by else None,
                        title=said[:200],
                        link=LINKS[row.kind].format(ref=row.ref) if row.kind in LINKS else "",
                        subject=f"{row.kind}:{row.ref}")


def principal_of(sharer: Optional[str], body: Any) -> Tuple[str, str]:
    """`B2557`. Who a share names, as `(principal_kind, principal_id)`:
    `{"name": username}` for a person with an account here, `{"group": id}`
    for a group the sharer is in now. Anyone else's group is *not found*, as a
    group is to outsiders. The surfaces of phase 6 share through this."""
    from src.groups import groups_of
    from src.owner_ids import account_id_of
    body = body if isinstance(body, dict) else {}
    if body.get("group"):
        gid = str(body.get("group"))[:64]
        if gid not in groups_of(account_id_of(sharer) if sharer else None):
            raise GrantRefused("That isn't a group you're in.", 404)
        return "group", gid
    name = str(body.get("name") or "").strip().lower()[:120]
    if not name:
        raise GrantRefused("Name a person or pick a group to share with.")
    if sharer and name == sharer.lower():
        raise GrantRefused("It is yours already.")
    account_id = account_id_of(name)
    if not account_id:
        raise GrantRefused(f"There is no account named “{name[:60]}” on this Pantheon.", 404)
    return "account", account_id


def shares_on(db, kind: str, ref: Any, *, owner_id: Optional[str], auth: Any = None) -> List[Dict[str, Any]]:
    """`B2557`. The live shares of one thing as its owner sees them: a person
    by name, a group by id and name, each with its role."""
    auth = _auth(auth)
    out: List[Dict[str, Any]] = []
    for g in on(db, kind, ref, owner_id=owner_id):
        name = _who(auth, g.principal_kind, g.principal_id)
        if g.principal_kind == "group":
            out.append({"id": g.id, "group": g.principal_id, "name": name or "A group", "role": g.role})
        elif g.principal_kind == "install":
            out.append({"id": g.id, "everyone": True, "name": "Everyone", "role": g.role})
        else:
            out.append({"id": g.id, "name": name, "role": g.role})
    return out


def take_back(db, row, *, by: Optional[str], as_admin: bool = False, auth: Any = None) -> None:
    """Revoke a grant. It is kept, revoked, for the access review."""
    auth = _auth(auth)
    row.revoked_at = _now()
    _audit(db, auth, "revoke", row, by=by, detail={"role": row.role, **({"as_admin": True} if as_admin else {})})
    if row.kind == "chat":
        # `B2563`: the key to a labeled chat wrapped for them goes too.
        from src.chat_participants import after_revoke
        after_revoke(db, row)


def take_back_all(db, kind: str, ref: Any, *, owner_id: Optional[str], scope: str = "",
                  by: Optional[str] = None, auth: Any = None) -> int:
    """Revoke every grant on a thing that is going away."""
    rows = on(db, kind, ref, owner_id=owner_id, scope=scope)
    for row in rows:
        take_back(db, row, by=by, auth=auth)
    return len(rows)


def set_expiry(db, row, when: Optional[datetime], *, by: Optional[str], auth: Any = None) -> None:
    """Make a grant end at a time, or never. An admin's, from the access review."""
    auth = _auth(auth)
    if when is not None and when <= _now():
        raise GrantRefused("Pick a time that has not passed, or revoke it now.")
    was = row.expires_at
    row.expires_at = when
    row.updated_at = _now()
    _audit(db, auth, "grant_expiry", row, by=by,
           detail={"from": was.isoformat() + "Z" if was else None,
                   "to": when.isoformat() + "Z" if when else None, "as_admin": True})


# ── an account going away, and its export ──────────────────────────────────

def forget_account(account_id: Optional[str]) -> int:
    """An erased account's grants go: those on what it owned (which is erased
    with it) and those that reached it. Each is a revocation row of the audit,
    by the system. Answers how many."""
    from sqlalchemy import or_
    from core.database import Grant, SessionLocal
    if not account_id:
        return 0
    db = SessionLocal()
    try:
        auth = _auth()
        rows = db.query(Grant).filter(or_(Grant.owner_id == account_id,
                                          (Grant.principal_kind == "account") & (Grant.principal_id == account_id))).all()
        for row in rows:
            if row.revoked_at is None:
                _audit(db, auth, "revoke", row, by=None, detail={"role": row.role, "erased": True})
            db.delete(row)
        db.commit()
        return len(rows)
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """For a person's own export: what they share, and what reaches them."""
    from core.database import Grant, SessionLocal
    out: Dict[str, List[Dict[str, Any]]] = {"given": [], "received": []}
    if not account_id:
        return out
    db = SessionLocal()
    try:
        auth = _auth()
        for row in db.query(Grant).filter(Grant.owner_id == account_id).all():
            out["given"].append({**public_grant(row), "to": _who(auth, row.principal_kind, row.principal_id)})
        for row in db.query(Grant).filter(Grant.principal_kind == "account", Grant.principal_id == account_id).all():
            out["received"].append({**public_grant(row), "from": auth.username_for_id(row.owner_id)})
        return out
    finally:
        db.close()


def _iso(when: Optional[datetime]) -> Optional[str]:
    return when.isoformat() + "Z" if when else None


def public_grant(row) -> Dict[str, Any]:
    return {"id": row.id, "kind": row.kind, "item": row.label or row.ref, "role": row.role,
            "since": _iso(row.created_at), "expires": _iso(row.expires_at), "revoked": _iso(row.revoked_at)}


# ── the access review (Admin) ───────────────────────────────────────────────

def review(db, *, auth: Any = None) -> List[Dict[str, Any]]:
    """Who can reach what: every live grant, with whose thing it is, who it
    reaches (a group's grant names the group and how many are in it), the
    role, since when, until when and who gave it."""
    from sqlalchemy import func
    from core.database import Grant, Group, GroupMember
    auth = _auth(auth)
    names = {row.get("id"): name for name, row in (auth.users or {}).items() if isinstance(row, dict)}
    groups = {g.id: g.name for g in db.query(Group).all()}
    sizes = dict(db.query(GroupMember.group_id, func.count(GroupMember.id))
                 .filter(GroupMember.left_at.is_(None)).group_by(GroupMember.group_id).all())
    out = []
    for row in live(db.query(Grant), Grant).order_by(Grant.kind, Grant.label, Grant.created_at).all():
        group = row.principal_kind == "group"
        everyone = row.principal_kind == "install"
        to = ("Everyone" if everyone else groups.get(row.principal_id) if group
              else names.get(row.principal_id))
        out.append({**public_grant(row), "kind_words": KIND_WORDS.get(row.kind, row.kind),
                    "owner": names.get(row.owner_id) or "(no account)",
                    "to": to or "(gone)",
                    "to_kind": row.principal_kind,
                    "people": (int(sizes.get(row.principal_id, 0)) if group
                               else len(auth.users or {}) if everyone else 1),
                    "by": names.get(row.granted_by_id) if row.granted_by_id else None})
    return out


def live_grant(db, grant_id: Any):
    from core.database import Grant
    return live(db.query(Grant), Grant).filter(Grant.id == str(grant_id or "")).first()


AUDIT_CSV_COLUMNS = ("id", "ts", "action", "actor", "actor_id", "subject", "subject_id",
                     "group_id", "group", "detail", "row_hash")


def audit_csv(limit: int = 100000) -> str:
    """The access audit as CSV, oldest first, every row with its hash, for a
    reviewer to keep or check outside Pantheon."""
    from src.events import access_audit_rows
    rows = list(reversed(access_audit_rows(limit=limit)))
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(AUDIT_CSV_COLUMNS)
    for r in rows:
        w.writerow([_cell(json.dumps(r.get(c), sort_keys=True) if c == "detail" else r.get(c))
                    for c in AUDIT_CSV_COLUMNS])
    return buf.getvalue()


def _cell(value: Any) -> str:
    """A CSV cell a spreadsheet will not run: text starting = + - @ is quoted
    with a leading apostrophe (CWE-1236)."""
    text = "" if value is None else str(value)
    return "'" + text if text[:1] in ("=", "+", "-", "@", "\t", "\r") else text


# ── the move from the old shares, and back ──────────────────────────────────

def _old_shares(db) -> Tuple[List[Any], List[Any]]:
    from core.database import Board, DesignShare
    shares = db.query(DesignShare).all()
    boards = [b for b in db.query(Board).filter(Board.members.isnot(None), Board.members != "[]").all()
              if _members(b.members)]
    return shares, boards


def _members(raw: Any) -> List[Dict[str, str]]:
    try:
        value = json.loads(raw or "[]")
    except (TypeError, ValueError):
        return []
    return [m for m in value if isinstance(m, dict) and m.get("name")] if isinstance(value, list) else []


def move_old_shares(manager: Any, data_dir: str) -> Dict[str, int]:
    """Copy every old share into `grants` and empty the old rows. Answers how
    many of each moved, and how many named no account now (those stay only in
    the retired copy). Nothing moves without a retired copy."""
    from core.database import SessionLocal
    from src.retired_stores import retire
    db = SessionLocal()
    try:
        shares, boards = _old_shares(db)
        if not shares and not boards:
            return {}
        copy = {"design_shares": [{c.name: _jsonable(getattr(s, c.name)) for c in s.__table__.columns}
                                  for s in shares],
                "board_members": [{"board": b.id, "owner": b.owner, "owner_id": b.owner_id,
                                   "name": b.name, "members": _members(b.members)} for b in boards]}
        path = os.path.join(data_dir, "old-shares.json")
        with open(path, "w", encoding="utf-8") as fh:
            json.dump(copy, fh, indent=2)
        try:
            retire(data_dir, "pre-grants", [path],
                   note="Every share before shares became grants (B2554). To put them back, "
                        "run python -m src.access --restore with this build, then start the older one.")
        finally:
            os.remove(path)
        moved = {"design": 0, "system": 0, "note": 0, "board": 0, "no_account": 0}
        auth = manager

        def aid(name, given=None):
            if given:
                return given
            name = (name or "").strip().lower()
            return manager.account_id(name) if name in (manager.users or {}) else None

        from core.database import Grant
        for s in shares:
            owner, to = aid(s.owner, s.owner_id), aid(s.invitee, s.invitee_id)
            if s.kind in ("design", "system", "note") and owner and to and owner != to:
                role = s.role if s.role in ROLES else "viewer"
                row = Grant(id=s.id, kind=s.kind, ref=s.ref, scope=s.project or "", owner_id=owner,
                            principal_kind="account", principal_id=to, role=role,
                            label=(s.name or s.ref)[:200], granted_by_id=owner)
                db.add(row)
                db.flush()
                _audit(db, auth, "grant", row, by=None, detail={"role": role, "moved": True})
                moved[s.kind] += 1
            else:
                moved["no_account"] += 1
            db.delete(s)
        for b in boards:
            owner = aid(b.owner, b.owner_id)
            seen = set()
            for m in _members(b.members):
                to = aid(m.get("name"))
                role = BOARD_ROLE.get(m.get("role"), m.get("role"))
                if owner and to and to != owner and to not in seen and role in ROLES:
                    seen.add(to)
                    row = Grant(id=uuid.uuid4().hex, kind="board", ref=b.id, scope="", owner_id=owner,
                                principal_kind="account", principal_id=to, role=role,
                                label=(b.name or b.id)[:200], granted_by_id=owner)
                    db.add(row)
                    db.flush()
                    _audit(db, auth, "grant", row, by=None, detail={"role": role, "moved": True})
                    moved["board"] += 1
                else:
                    moved["no_account"] += 1
            b.members = "[]"
        db.commit()
        logger.info("Moved old shares into grants: %s",
                    ", ".join(f"{k} {v}" for k, v in moved.items() if v))
        return moved
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _jsonable(value: Any) -> Any:
    return value.isoformat() if isinstance(value, datetime) else value


def move_old_shares_at_start(manager: Any) -> None:
    """The app's start. A failure leaves the old rows where they are, for the
    next start; until then those shares do not open, and the log says why."""
    try:
        data_dir = os.path.dirname(getattr(manager, "auth_path", "") or "") or "data"
        move_old_shares(manager, data_dir)
    except Exception as e:  # noqa: BLE001 — the old rows are kept
        logger.error("Could not move the old shares into grants this start; they are kept "
                     "as they were and moved at the next start: %s", e)


def restore_old_shares(manager: Any) -> Dict[str, int]:
    """The rollback: every live grant from one person to another goes back
    into `design_shares` and `boards.members`, as a build from before this
    phase reads them, and leaves `grants`. A grant to a group has no old form
    and stays; the count says how many."""
    from core.database import Board, DesignShare, Grant, SessionLocal
    db = SessionLocal()
    out = {"design": 0, "system": 0, "note": 0, "board": 0, "group_kept": 0}
    try:
        names = {row.get("id"): name for name, row in (manager.users or {}).items() if isinstance(row, dict)}
        for g in live(db.query(Grant), Grant).all():
            if g.principal_kind != "account":
                out["group_kept"] += 1
                continue
            owner, to = names.get(g.owner_id), names.get(g.principal_id)
            if not owner or not to:
                continue
            if g.kind == "board":
                board = db.query(Board).filter(Board.id == g.ref).first()
                if board is not None:
                    members = _members(board.members)
                    members.append({"name": to, "role": {"manager": "admin", "commenter": "viewer"}.get(g.role, g.role)})
                    board.members = json.dumps(members)
            else:
                db.add(DesignShare(id=g.id, kind=g.kind, owner=owner, owner_id=g.owner_id,
                                   project=g.scope or "", ref=g.ref, name=g.label or g.ref,
                                   invitee=to, invitee_id=g.principal_id,
                                   role="editor" if g.role == "manager" else g.role))
            db.delete(g)
            out[g.kind] += 1
        db.commit()
        return out
    finally:
        db.close()


def main(argv: Optional[Iterable[str]] = None) -> int:
    """`python -m src.access --restore` puts grants back into the old shares."""
    import argparse
    parser = argparse.ArgumentParser(prog="python -m src.access")
    parser.add_argument("--restore", action="store_true", required=True,
                        help="put every person-to-person grant back into the old share rows")
    parser.parse_args(list(argv) if argv is not None else None)
    from core.auth import AuthManager
    from core.database import init_db
    init_db()
    print(restore_old_shares(AuthManager()))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
