# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2492` — a note shared with another account by name.

A note's owner invites another account on this Pantheon **by name** as:

* **viewer** — reads the note's words;
* **editor** — and changes them: the title, the text and the checklist.

The note stays the owner's. Its pin, colour, tags, reminder, archive and
delete are the owner's alone, and so are sharing, changing a share and taking
one back. The assistant has no way to share a note: `manage_notes` has no
such action, and it reads only its own person's notes.

`B2554`: the shares are grants (`src/access.py`), `kind` "note" and `ref` the
note's id, filed by account id; an account's export and erase cover them from
both sides there. This module is the one place a route asks who may read or
change a note: a note that is neither yours nor shared with you is *not
found*, the same answer as a note that does not exist.
"""

from __future__ import annotations

from src import access as grants  # `B2554`: every share is a grant
from src.owner_ids import account_id_of, owns as _owns  # `B2551`: account id first
import json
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
    from core.database import Note
    note = db.query(Note).filter(Note.id == str(note_id)).first()
    if note is None:
        raise AccessRefused(NOT_FOUND, 404)
    if user is None or _owns(note, user):
        return NoteAccess(note, "owner")
    me = account_id_of(user)
    owner_id = _owner_id(note)
    role = grants.resolve(db, me, KIND, note.id, owner_id=owner_id)
    if role is None or role == "owner":
        raise AccessRefused(NOT_FOUND, 404)
    mine = next((g for g in grants.on(db, KIND, note.id, owner_id=owner_id)
                 if g.principal_kind == "account" and g.principal_id == me), None)
    return NoteAccess(note, _note_role(role), mine.id if mine else None)


def _owner_id(note) -> Optional[str]:
    return getattr(note, "owner_id", None) or account_id_of(note.owner)


def _note_role(role: Optional[str]) -> str:
    """A note has two roles; a higher grant reads as an editor."""
    return "editor" if grants.RANK.get(role or "", 0) >= grants.RANK["editor"] else "viewer"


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
    return {"id": row.id, "invitee": grants.name_of(row.principal_id), "role": _note_role(row.role)}


def share_note(db, user: Optional[str], access: NoteAccess, invitee: Any, role: Any) -> Dict[str, Any]:
    """Invite `invitee` by name, or change their role. The owner's only.
    Adds the row; the caller commits."""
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
    try:
        row = grants.give(db, kind=KIND, ref=note.id, owner_id=_owner_id(note),
                          principal_id=account_id_of(name), role=role, by=user,
                          label=(note.title or "Untitled note")[:120], cap=SHARES_MAX)
    except grants.GrantRefused as e:
        raise AccessRefused(e.sentence, e.status)
    return public_share(row)


def note_shares(db, access: NoteAccess) -> List[Dict[str, Any]]:
    need(access, "owner")
    rows = [public_share(r) for r in grants.on(db, KIND, access.note.id, owner_id=_owner_id(access.note))]
    return sorted(rows, key=lambda r: r["invitee"] or "")


def unshare_note(db, access: NoteAccess, share_id: str) -> None:
    """The owner takes a share of this note back. Adds the delete; the
    caller commits."""
    need(access, "owner")
    row = grants.live_grant(db, share_id)
    if row is None or row.kind != KIND or row.ref != access.note.id or row.owner_id != _owner_id(access.note):
        raise AccessRefused("There is no such share of this note.", 404)
    grants.take_back(db, row, by=access.note.owner)


def share_counts(db, owner: Optional[str]) -> Dict[str, int]:
    """How many accounts each of `owner`'s notes is shared with."""
    return grants.counts(db, KIND, account_id_of(owner)) if owner else {}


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
    from core.database import Note
    if not user:
        return []
    me = account_id_of(user)
    by_id: Dict[str, Any] = {}
    for r in grants.reaching(db, me, (KIND,)):
        by_id.setdefault(r.ref, r)
    if not by_id:
        return []
    notes = (db.query(Note)
             .filter(Note.id.in_(list(by_id)), Note.archived == False)  # noqa: E712
             .order_by(Note.updated_at.desc()).all())
    out = []
    for n in notes:
        r = by_id[n.id]
        if _owner_id(n) != r.owner_id:
            continue
        role = grants.resolve(db, me, KIND, n.id, owner_id=r.owner_id)
        out.append(shared_note_dict(n, _note_role(role), r.id))
    return out


def drop_note_shares(db, note_id: str) -> None:
    """Revoke a note's shares; called wherever the note itself is deleted."""
    from core.database import Grant
    for row in grants.live(db.query(Grant), Grant).filter(Grant.kind == KIND, Grant.ref == str(note_id)).all():
        grants.take_back(db, row, by=None)
