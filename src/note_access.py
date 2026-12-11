# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2492` — a note shared with another account by name.

A note's owner invites another account on this Pantheon **by name** as:

* **viewer** — reads the note's words;
* **editor** — and changes them: the title, the text and the checklist.

The note stays the owner's. Its pin, colour, tags, reminder, archive and
delete are the owner's alone, and so are sharing, changing a share and taking
one back. The assistant has no way to share a note: `manage_notes` has no
such action, and it reads only its own person's notes.

The shares are rows of the studio's one sharing table, `design_shares`, with
`kind` "note" and `ref` the note's id, so an account's export and erase
already cover them from both sides (`owner` and `invitee`,
`src/account_data.py`). This module is the one place a route asks who may
read or change a note: a note that is neither yours nor shared with you is
*not found*, the same answer as a note that does not exist.
"""

from __future__ import annotations

from src.owner_ids import owned as _owned, owns as _owns  # `B2551`: account id first
import json
import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src.design_access import AccessRefused, account_exists

KIND = "note"
ROLES = ("viewer", "editor")
RANK = {"viewer": 1, "editor": 2, "owner": 3}
SHARES_MAX = 50
# What an editor may change. The rest of a note is how its owner files it.
WORD_FIELDS = frozenset({"title", "content", "items", "note_type"})
NOT_FOUND = "Note not found"


@dataclass(frozen=True)
class NoteAccess:
    note: Any
    role: str
    share_id: Optional[str] = None

    @property
    def mine(self) -> bool:
        return self.role == "owner"


def note_access(db, user: Optional[str], note_id: str) -> NoteAccess:
    """The caller's own note, or one shared with them — or 404."""
    from core.database import DesignShare, Note
    note = db.query(Note).filter(Note.id == str(note_id)).first()
    if note is None:
        raise AccessRefused(NOT_FOUND, 404)
    if user is None or _owns(note, user):
        return NoteAccess(note, "owner")
    row = (db.query(DesignShare)
           .filter(DesignShare.kind == KIND, DesignShare.ref == note.id,
                   DesignShare.owner == (note.owner or ""), _owned(DesignShare, user, name_column="invitee", id_column="invitee_id"))
           .first())
    if row is None:
        raise AccessRefused(NOT_FOUND, 404)
    return NoteAccess(note, row.role if row.role in ROLES else "viewer", row.id)


def need(access: NoteAccess, at_least: str) -> NoteAccess:
    """`access`, if its role reaches `at_least`; otherwise a 403 in words."""
    if RANK.get(access.role, 0) >= RANK[at_least]:
        return access
    owner = access.note.owner
    if at_least == "owner":
        raise AccessRefused(f"Only {owner}, whose note it is, can do that.", 403)
    raise AccessRefused(f"You can read this note, not change it: {owner} shared it with you as a viewer. "
                        f"Ask them to make you an editor.", 403)


def check_fields(access: NoteAccess, fields) -> None:
    """An editor changes a shared note's words and nothing else."""
    if access.mine:
        return
    need(access, "editor")
    other = sorted(set(fields) - WORD_FIELDS - {"base"})
    if other:
        raise AccessRefused(f"You can change this note's words. Its {', '.join(other)} "
                            f"{'is' if len(other) == 1 else 'are'} {access.note.owner}'s to set.", 403)


def _clean_role(raw: Any) -> str:
    role = str(raw or "").strip().lower()
    if role not in ROLES:
        raise AccessRefused("“role” is viewer or editor.")
    return role


def public_share(row) -> Dict[str, Any]:
    return {"id": row.id, "invitee": row.invitee, "role": row.role}


def share_note(db, user: Optional[str], access: NoteAccess, invitee: Any, role: Any) -> Dict[str, Any]:
    """Invite `invitee` by name, or change their role. The owner's only.
    Adds the row; the caller commits."""
    from core.database import DesignShare
    need(access, "owner")
    if not user:
        raise AccessRefused("Sign in to share a note.", 403)
    name = str(invitee or "").strip()
    if not name:
        raise AccessRefused("Type the name of the account to share with.")
    if name == user:
        raise AccessRefused("It is yours already.")
    if not account_exists(name):
        raise AccessRefused(f"There is no account named “{name[:60]}” on this Pantheon.", 404)
    role = _clean_role(role)
    note = access.note
    q = db.query(DesignShare).filter(DesignShare.kind == KIND, DesignShare.owner == user,
                                     DesignShare.ref == note.id)
    row = q.filter(DesignShare.invitee == name).first()
    if row is None:
        if q.count() >= SHARES_MAX:
            raise AccessRefused(f"One note is shared with at most {SHARES_MAX} accounts.")
        row = DesignShare(id=uuid.uuid4().hex, kind=KIND, owner=user, project="", ref=note.id,
                          invitee=name)
        db.add(row)
        # Sessions here do not autoflush, so a second share in the same
        # session would not find this row and would insert a duplicate.
        db.flush()
    row.role = role
    row.name = (note.title or "Untitled note")[:120]
    return public_share(row)


def note_shares(db, access: NoteAccess) -> List[Dict[str, Any]]:
    from core.database import DesignShare
    need(access, "owner")
    rows = (db.query(DesignShare)
            .filter(DesignShare.kind == KIND, DesignShare.owner == (access.note.owner or ""),
                    DesignShare.ref == access.note.id)
            .order_by(DesignShare.invitee).all())
    return [public_share(r) for r in rows]


def unshare_note(db, access: NoteAccess, share_id: str) -> None:
    """The owner takes a share of this note back. Adds the delete; the
    caller commits."""
    from core.database import DesignShare
    need(access, "owner")
    row = (db.query(DesignShare)
           .filter(DesignShare.id == str(share_id), DesignShare.kind == KIND,
                   DesignShare.ref == access.note.id, DesignShare.owner == (access.note.owner or ""))
           .first())
    if row is None:
        raise AccessRefused("There is no such share of this note.", 404)
    db.delete(row)


def share_counts(db, owner: Optional[str]) -> Dict[str, int]:
    """How many accounts each of `owner`'s notes is shared with."""
    from sqlalchemy import func
    from core.database import DesignShare
    if not owner:
        return {}
    rows = (db.query(DesignShare.ref, func.count(DesignShare.id))
            .filter(DesignShare.kind == KIND, DesignShare.owner == owner)
            .group_by(DesignShare.ref).all())
    return {ref: n for ref, n in rows}


def shared_note_dict(note, role: str, share_id: Optional[str]) -> Dict[str, Any]:
    """A note as its invitee sees it: its words and whose it is. Not the
    owner's tags, reminder, picture or agent runs."""
    items = None
    if note.items:
        try:
            raw = json.loads(note.items)
        except (json.JSONDecodeError, TypeError):
            raw = None
        if isinstance(raw, list):
            items = [{"text": str(it.get("text") or ""), "done": bool(it.get("done"))}
                     for it in raw if isinstance(it, dict)]
    return {
        "id": note.id,
        "title": note.title or "",
        "content": note.content,
        "items": items,
        "note_type": note.note_type or "note",
        "color": note.color,
        "updated_at": note.updated_at.isoformat() if getattr(note, "updated_at", None) else None,
        "shared": {"share": share_id, "owner": note.owner, "role": role},
    }


def notes_shared_with(db, user: Optional[str]) -> List[Dict[str, Any]]:
    """*Shared with you*: every note someone shared with the caller, not
    archived, newest change first."""
    from core.database import DesignShare, Note
    if not user:
        return []
    rows = db.query(DesignShare).filter(DesignShare.kind == KIND, _owned(DesignShare, user, name_column="invitee", id_column="invitee_id")).all()
    by_id = {r.ref: r for r in rows}
    if not by_id:
        return []
    notes = (db.query(Note)
             .filter(Note.id.in_(list(by_id)), Note.archived == False)  # noqa: E712
             .order_by(Note.updated_at.desc()).all())
    out = []
    for n in notes:
        r = by_id[n.id]
        if n.owner != r.owner:
            continue
        out.append(shared_note_dict(n, r.role if r.role in ROLES else "viewer", r.id))
    return out


def drop_note_shares(db, note_id: str) -> None:
    """Delete a note's shares; called wherever the note itself is deleted."""
    from core.database import DesignShare
    db.query(DesignShare).filter(DesignShare.kind == KIND, DesignShare.ref == str(note_id)).delete(
        synchronize_session=False)
