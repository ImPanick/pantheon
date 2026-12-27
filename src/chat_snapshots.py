# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2561` · A chat shared as a read-only copy.

Team collaboration plan, phase 7, part 1 (the owner, 2026-12-11: *"Shared
chats, shared IDE access (on select repos/projects) etc…"*). A chat was its
owner's alone: every route answered *not found* to anyone else, and the only
way to show it to someone was an export file. Now its owner shares a copy:

* the copy holds each message's words, who said it (you or the model, and
  which model) and when, as the chat was at that moment; what is sent,
  edited or deleted later is not in it, and the model's reasoning and its
  tool calls stay out of it;
* it is shared by grants of kind ``snapshot`` (`src/access.py`), with people
  or with a group the owner is in, to read; the access review, the audit,
  an export and an erasure cover it as they cover a document's;
* someone it does not reach gets *not found*, as for anything else (C32).

Three kinds of chat are never copied (the plan's controls that would regress
if sharing shipped carelessly): a Nobody chat, which keeps nothing (C17); an
air-gapped one, which stays on its own store (C12); and, until each person
can be given its key, a labeled one (C11). A copy goes with its chat, when
the chat takes a label (as its memories are set aside, `B2421`), and with
its owner's account.
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional

from src import access as grants
from src.design_access import AccessRefused
from src.owner_ids import account_id_of, owns

KIND = "snapshot"
ROLES = ("viewer",)
SHARES_MAX = 50
NOT_FOUND = "Shared chat not found"
#: The copy's words, at most. A chat longer than this is exported instead.
MAX_BYTES = 5 * 1024 * 1024
_THINK = re.compile(r"<think>[\s\S]*?</think>|<think>[\s\S]*$")


@dataclass(frozen=True)
class SnapAccess:
    snap: Any
    role: str
    user: str

    @property
    def mine(self) -> bool:
        return self.role == "owner"


# ── what may be copied ──────────────────────────────────────────────────────

def refusal(db, chat) -> Optional[str]:
    """Why this chat can't be shared, or None."""
    from src.nobody_mode import is_nobody_session_name
    if chat is None:
        return NOT_FOUND
    if is_nobody_session_name(getattr(chat, "name", None)):
        return "A Nobody chat keeps nothing, so there is nothing to share."
    if getattr(chat, "compartment", None):
        return "This chat is air-gapped: it stays on its own store and is never shared."
    if getattr(chat, "label_set", None):
        return "A labeled chat can't be shared as a copy."
    from src.apollo.spaces import edge_of_chat
    if edge_of_chat(db, getattr(chat, "owner", None), getattr(chat, "id", None)):   # `B2954`
        return "This chat is in an airgapped space, which shares nothing, so it stays yours alone."
    return None


def _entry(raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    role = str(raw.get("role") or "")
    if role not in ("user", "assistant"):
        return None
    text = _THINK.sub("", str(raw.get("text") or "")).strip()
    if not text:
        return None
    return {"role": role, "text": text, "model": str(raw.get("model") or "") if role == "assistant" else "",
            "at": str(raw.get("timestamp") or "")}


def take(db, chat, user: str, entries: Iterable[Dict[str, Any]]) -> Any:
    """Copy the chat as it is now. The owner's only; the caller commits."""
    from core.database import ChatSnapshot
    if not owns(chat, user):
        raise AccessRefused("Chat not found", 404)
    why = refusal(db, chat)
    if why:
        raise AccessRefused(why, 409)
    kept = [e for e in (_entry(r) for r in entries) if e]
    if not kept:
        raise AccessRefused("This chat has no messages to share yet.", 409)
    body = json.dumps(kept, ensure_ascii=False)
    if len(body.encode("utf-8")) > MAX_BYTES:
        raise AccessRefused("This chat is too long to share as a copy. Export it instead.", 413)
    snap = ChatSnapshot(id=uuid.uuid4().hex, session_id=chat.id,
                        owner_id=getattr(chat, "owner_id", None) or account_id_of(user),
                        title=(chat.name or "Untitled chat")[:200], entries=body, message_count=len(kept))
    db.add(snap)
    db.flush()
    return snap


# ── who may read one ────────────────────────────────────────────────────────

def role_of(db, snap, user: Optional[str]) -> Optional[str]:
    me = account_id_of(user) if user else None
    if snap is None or not me:
        return None
    if snap.owner_id == me:
        return "owner"
    role = grants.resolve(db, me, KIND, snap.id, owner_id=snap.owner_id)
    return "viewer" if role else None


def snapshot_access(db, user: Optional[str], snap_id: Any, *, owner: bool = False) -> SnapAccess:
    from core.database import ChatSnapshot
    if user is None:
        raise AccessRefused("Authentication required", 403)
    snap = db.query(ChatSnapshot).filter(ChatSnapshot.id == str(snap_id)).first()
    role = role_of(db, snap, user)
    if role is None:
        raise AccessRefused(NOT_FOUND, 404)
    if owner and role != "owner":
        raise AccessRefused("Only the person who shared this chat can do that.", 403)
    return SnapAccess(snap, role, user)


def _iso(when) -> Optional[str]:
    return when.isoformat() + "Z" if when else None


def view(db, access: SnapAccess) -> Dict[str, Any]:
    s = access.snap
    try:
        messages = json.loads(s.entries or "[]")
    except ValueError:
        messages = []
    out = {"id": s.id, "title": s.title, "taken_at": _iso(s.taken_at), "role": access.role,
           "owner": grants.name_of(s.owner_id) or "Former member", "messages": messages}
    if access.mine:
        out["chat_id"] = s.session_id
    return out


def _line(s, role: str) -> Dict[str, Any]:
    return {"id": s.id, "title": s.title, "taken_at": _iso(s.taken_at), "message_count": s.message_count,
            "owner": grants.name_of(s.owner_id) or "Former member", "role": role}


def listing(db, user: Optional[str]) -> Dict[str, List[Dict[str, Any]]]:
    """The caller's own copies, with how many each reaches, and the copies
    others shared with them, newest first."""
    from core.database import ChatSnapshot
    me = account_id_of(user) if user else None
    out: Dict[str, List[Dict[str, Any]]] = {"mine": [], "shared": []}
    if not me:
        return out
    for s in db.query(ChatSnapshot).filter(ChatSnapshot.owner_id == me).order_by(ChatSnapshot.taken_at.desc()):
        out["mine"].append({**_line(s, "owner"), "owner": None, "chat_id": s.session_id,
                            "shared_with": len(grants.on(db, KIND, s.id, owner_id=me))})
    refs = {g.ref: g for g in grants.reaching(db, me, (KIND,))}
    if refs:
        for s in (db.query(ChatSnapshot).filter(ChatSnapshot.id.in_(list(refs)))
                  .order_by(ChatSnapshot.taken_at.desc())):
            if s.owner_id != me and s.owner_id == refs[s.id].owner_id:
                out["shared"].append(_line(s, "viewer"))
    return out


# ── sharing ─────────────────────────────────────────────────────────────────

def share(db, access: SnapAccess, body: Dict[str, Any]) -> List[Dict[str, Any]]:
    role = str(body.get("role") or "viewer").strip().lower()
    if role not in ROLES:
        raise AccessRefused("A shared chat is read only: “role” is viewer.")
    try:
        kind, principal = grants.principal_of(access.user, body)
        grants.give(db, kind=KIND, ref=access.snap.id, owner_id=access.snap.owner_id,
                    principal_kind=kind, principal_id=principal, role=role, by=access.user,
                    label=access.snap.title[:120], cap=SHARES_MAX)
    except grants.GrantRefused as e:
        raise AccessRefused(e.sentence, e.status)
    db.flush()
    return shares(db, access)


def shares(db, access: SnapAccess) -> List[Dict[str, Any]]:
    return grants.shares_on(db, KIND, access.snap.id, owner_id=access.snap.owner_id)


def unshare(db, access: SnapAccess, share_id: str) -> None:
    row = grants.live_grant(db, share_id)
    if row is None or row.kind != KIND or row.ref != access.snap.id or row.owner_id != access.snap.owner_id:
        raise AccessRefused("There is no such share of this chat.", 404)
    grants.take_back(db, row, by=access.user)


def withdraw(db, snap, by: Optional[str]) -> int:
    """The copy goes, and every share of it ends, each a row of the access
    audit. The caller commits."""
    n = grants.take_back_all(db, KIND, snap.id, owner_id=snap.owner_id, by=by)
    db.delete(snap)
    return n


def chat_gone(db, session_id: str, by: Optional[str] = None) -> int:
    """The chat was deleted, or took a label: its copies go with it."""
    from core.database import ChatSnapshot
    rows = db.query(ChatSnapshot).filter(ChatSnapshot.session_id == str(session_id)).all()
    for s in rows:
        withdraw(db, s, by)
    return len(rows)


# ── an account going away, and its export ──────────────────────────────────

def forget_account(account_id: Optional[str]) -> int:
    """An erased account's copies go. Their grants go with every other grant
    of the account (`access.forget_account`)."""
    from core.database import ChatSnapshot, SessionLocal
    if not account_id:
        return 0
    db = SessionLocal()
    try:
        n = db.query(ChatSnapshot).filter(ChatSnapshot.owner_id == account_id).delete(synchronize_session=False)
        db.commit()
        return n
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """For a person's own export: the copies they shared. The words are their
    chat's, which the export already holds."""
    from core.database import ChatSnapshot, SessionLocal
    if not account_id:
        return []
    db = SessionLocal()
    try:
        return [{"id": s.id, "chat_id": s.session_id, "title": s.title, "taken_at": _iso(s.taken_at),
                 "message_count": s.message_count,
                 "shared_with": [g.get("name") for g in grants.shares_on(db, KIND, s.id, owner_id=account_id)]}
                for s in db.query(ChatSnapshot).filter(ChatSnapshot.owner_id == account_id).all()]
    finally:
        db.close()
