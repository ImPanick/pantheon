# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2562` · People take part in a chat live.

Team collaboration plan, phase 7, part 2 (the owner, 2026-12-11: *"Shared
chats, shared IDE access (on select repos/projects) etc…"*). A copy
(`B2561`) shows a chat as it was; this lets its owner bring people into the
chat itself:

* the owner shares the chat by grants of kind ``chat`` (`src/access.py`),
  with a person or a group they are in: ``viewer`` reads it as it goes,
  ``editor`` also sends to it; anyone else gets *not found* (C32);
* each message a person sends records who sent it (``author_id``, on the
  message and its row), and everyone sees it by their name; someone whose
  account is gone reads as *Former member*, and nothing they wrote is
  deleted;
* a turn runs as the person who sent it, on the chat's model, and only where
  that model is the whole install's (an install keeps one key per provider);
  never on a model or key that is the owner's alone. What is personal to the
  sender stays out of someone else's chat: their turn reads none of their
  memories, documents or writing style, reaches none of their other chats,
  teaches no skill and writes no memory (`GUEST`). A file can't be sent in
  yet, since it would be read from the sender's own uploads;
* a turn a participant sends to a paid model is logged to them and charged to
  the group the chat reached them through, which can refuse it once its month
  is spent; a local model has no cap;
* only one answer runs at a time in a chat with participants, so one person
  never stops another's;
* a Nobody or air-gapped chat is never shared; a shared chat can't be
  renamed into a Nobody chat or have its labels changed while it has
  participants, and a participant can't send a Nobody turn into it (C17,
  C11, C12);
* `B2563` · a labeled chat is shared with people by name, never a group:
  each gets a copy of its key wrapped by their own label keys
  (`src/label_crypto.py`), reads and writes it only through that copy, and
  loses the copy when taken out. Each time they open it is a row of the label
  audit, and each is told for themselves before a turn of theirs reaches a
  cloud provider (C11, C13);
* the chat's deletion ends every share of it.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List, Optional, Tuple

from src import access as grants
from src import label_crypto
from src.design_access import AccessRefused
from src.nobody_mode import TurnPolicy
from src.owner_ids import account_id_of, owns

KIND = "chat"
ROLES = ("viewer", "editor")
SHARES_MAX = 50
NOT_FOUND = "Chat not found"
BUSY = "An answer is still coming in this chat. Send yours once it has finished."
_THINK = re.compile(r"<think>[\s\S]*?</think>|<think>[\s\S]*$")

#: What a participant's turn may not do in someone else's chat: read their own
#: memories, documents or writing style into it, reach their other chats, or
#: learn a skill from it. Everything else is the turn's own policy.
GUEST = TurnPolicy(shared_memory_read=False, rag=False, style_profile=False,
                   cross_chat_tools=False, skill_learning=False)


def owner_id_of(chat) -> Optional[str]:
    return getattr(chat, "owner_id", None) or account_id_of(getattr(chat, "owner", None))


# ── what may be shared ──────────────────────────────────────────────────────

AIRGAPPED = "This chat is air-gapped: it stays on its own store and is never shared."


def refusal(chat, db=None) -> Optional[str]:
    """Why this chat can't have participants, or None. With *db*, a label
    that air-gaps its chats refuses too, wherever the chat is stored."""
    from src.nobody_mode import is_nobody_session_name
    if chat is None:
        return NOT_FOUND
    if is_nobody_session_name(getattr(chat, "name", None)):
        return "A Nobody chat keeps nothing, so no one else can join it."
    if getattr(chat, "compartment", None):
        return AIRGAPPED
    if db is not None and getattr(chat, "label_set", None):
        from src.label_policy import policy_for_set
        if policy_for_set(db, chat.label_set).isolation == "airgap":
            return AIRGAPPED
    if db is not None and _in_an_airgapped_space(db, chat):
        return AIRGAPPED
    return None


def _in_an_airgapped_space(db, chat) -> bool:
    """`B2944`. An airgapped Apollo space is its owner's alone."""
    from src.apollo.spaces import edge_of_chat
    return edge_of_chat(db, getattr(chat, "owner", None), getattr(chat, "id", None)) is not None


def has_participants(db, chat) -> bool:
    if chat is None:
        return False
    return bool(grants.on(db, KIND, chat.id, owner_id=owner_id_of(chat)))


# ── who may read or send ────────────────────────────────────────────────────

def role_of(db, chat, user: Optional[str]) -> Optional[str]:
    """``owner``, ``editor`` (may send), ``viewer`` (may read), or None."""
    if chat is None or not user:
        return None
    if owns(chat, user):
        return "owner"
    if refusal(chat, db):
        return None
    me = account_id_of(user)
    role = grants.resolve(db, me, KIND, chat.id, owner_id=owner_id_of(chat)) if me else None
    if role is None:
        return None
    if getattr(chat, "label_set", None) and me not in label_crypto.participant_key_holders(db, chat.id):
        return None   # `B2563`: a labeled chat reaches only who holds its key
    return "editor" if grants.RANK.get(role, 0) >= grants.RANK["editor"] else "viewer"


def chat_access(db, user: Optional[str], session_id: Any, *, send: bool = False) -> Tuple[Any, str]:
    """The chat and the caller's role on it; *not found* for anyone it does
    not reach, and a refusal to send for someone who may only read."""
    from core.database import Session as DbSession
    if user is None:
        raise AccessRefused("Authentication required", 401)
    chat = db.query(DbSession).filter(DbSession.id == str(session_id)).first()
    role = role_of(db, chat, user)
    if role is None:
        raise AccessRefused(NOT_FOUND, 404)
    if send and role == "viewer":
        raise AccessRefused("You can read this chat, but its owner hasn't let you send to it.", 403)
    return chat, role


def sender_role(session_id: Any, user: Optional[str]) -> Optional[str]:
    """For the chat route: ``editor`` when *user* may send to a chat that is
    not theirs, else None. Opens its own database session."""
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        try:
            _, role = chat_access(db, user, session_id, send=True)
        except AccessRefused:
            return None
        return role if role == "editor" else None
    finally:
        db.close()


def shared_now(session_id: Any) -> bool:
    """Whether the chat has anyone in it besides its owner. Opens its own
    database session."""
    from core.database import Session as DbSession, SessionLocal
    db = SessionLocal()
    try:
        chat = db.query(DbSession).filter(DbSession.id == str(session_id)).first()
        return has_participants(db, chat)
    finally:
        db.close()


# ── the chat as its participants see it ─────────────────────────────────────

def _name(account_id: Optional[str]) -> str:
    return grants.name_of(account_id) or "Former member"


def author_name(account_id: Optional[str], viewer: Optional[str]) -> str:
    """Who sent a message, as *viewer* reads it: "You" for their own."""
    me = account_id_of(viewer) if viewer else None
    return "You" if account_id and account_id == me else _name(account_id)


def entries(history: Iterable[Any], chat, viewer: Optional[str]) -> List[Dict[str, Any]]:
    """The chat's messages as everyone in it reads them: the words (the
    model's reasoning and tool calls left out), who said each and when. A
    message with no author is its owner's, from before the chat was shared."""
    from routes.session_routes import _message_metadata, _message_role, _message_text
    me = account_id_of(viewer) if viewer else None
    owner_id = owner_id_of(chat)
    out: List[Dict[str, Any]] = []
    for message in history or []:
        meta = _message_metadata(message)
        role = _message_role(message)
        if meta.get("hidden") or role not in ("user", "assistant"):
            continue
        text = _THINK.sub("", _message_text(message)).strip()
        if not text:
            continue
        item: Dict[str, Any] = {"role": role, "text": text, "at": str(meta.get("timestamp") or "")}
        if role == "user":
            author = meta.get("author_id") or owner_id
            item["author"] = "You" if author and author == me else _name(author)
        else:
            item["model"] = str(meta.get("model") or "")
        out.append(item)
    return out


def view(db, chat, role: str, user: str, history: Iterable[Any], *, after: int = 0,
         running: bool = False) -> Dict[str, Any]:
    items = entries(history, chat, user)
    after = max(0, min(int(after or 0), len(items)))
    return {"id": chat.id, "title": chat.name or "Untitled chat", "role": role,
            "owner": "You" if role == "owner" else _name(owner_id_of(chat)),
            "count": len(items), "after": after, "messages": items[after:], "running": bool(running)}


def listing(db, user: Optional[str]) -> List[Dict[str, Any]]:
    """The chats others brought the caller into, most recent first."""
    from core.database import Session as DbSession
    me = account_id_of(user) if user else None
    if not me:
        return []
    refs = {}
    for g in grants.reaching(db, me, (KIND,)):
        refs.setdefault(g.ref, g)
    if not refs:
        return []
    out = []
    for chat in db.query(DbSession).filter(DbSession.id.in_(list(refs))).all():
        if owner_id_of(chat) != refs[chat.id].owner_id or owner_id_of(chat) == me:
            continue
        role = role_of(db, chat, user)
        if role is None:
            continue
        when = chat.last_message_at or chat.updated_at
        out.append({"id": chat.id, "title": chat.name or "Untitled chat", "owner": _name(owner_id_of(chat)),
                    "role": role, "last_message_at": when.isoformat() + "Z" if when else None})
    out.sort(key=lambda c: c["last_message_at"] or "", reverse=True)
    return out


# ── sharing ─────────────────────────────────────────────────────────────────

def _owner_only(db, user: str, session_id: Any):
    chat, role = chat_access(db, user, session_id)
    if role != "owner":
        raise AccessRefused("Only the chat's owner can change who is in it.", 403)
    return chat


def share(db, user: str, session_id: Any, body: Dict[str, Any]) -> List[Dict[str, Any]]:
    chat = _owner_only(db, user, session_id)
    why = refusal(chat, db)
    if why:
        raise AccessRefused(why, 409)
    role = str(body.get("role") or "viewer").strip().lower()
    if role not in ROLES:
        raise AccessRefused("A chat is shared to read (viewer) or to read and send (editor).")
    owner_id = owner_id_of(chat)
    if not owner_id:
        raise AccessRefused(NOT_FOUND, 404)
    try:
        kind, principal = grants.principal_of(user, body)
        if getattr(chat, "label_set", None) and kind != "account":
            raise AccessRefused(LABELED_BY_NAME, 409)
        grants.give(db, kind=KIND, ref=chat.id, owner_id=owner_id, principal_kind=kind,
                    principal_id=principal, role=role, by=user,
                    label=(chat.name or "Untitled chat")[:120], cap=SHARES_MAX)
    except grants.GrantRefused as e:
        raise AccessRefused(e.sentence, e.status)
    db.flush()
    if getattr(chat, "label_set", None):
        try:
            label_crypto.wrap_for_participant(db, chat.id, principal)
        except label_crypto.LabelKeyMissing:
            raise AccessRefused("This chat's label key isn't available here right now, so it "
                                "can't be shared. Try again once its key is back.", 423)
    return shares(db, user, session_id)


#: `B2563`. Why a labeled chat isn't shared with a group.
LABELED_BY_NAME = ("A labeled chat is shared with people by name, each with their own key "
                   "to it, never with a group.")


def prune_keys(db, chat) -> int:
    """Delete the copies of a labeled chat's key held by anyone the chat no
    longer reaches (taken out, or their share ran out). Answers how many."""
    if chat is None:
        return 0
    db.flush()
    gone = [a for a in label_crypto.participant_key_holders(db, chat.id)
            if grants.resolve(db, a, KIND, chat.id, owner_id=owner_id_of(chat)) is None]
    return label_crypto.drop_participant_keys(db, chat.id, gone) if gone else 0


def after_revoke(db, row) -> int:
    """A share of a chat was taken back, by its owner or an admin: the key
    copy it gave goes with it (`B2563`)."""
    from core.database import Session as DbSession
    chat = db.query(DbSession).filter(DbSession.id == str(row.ref)).first()
    return prune_keys(db, chat)


def shares(db, user: str, session_id: Any) -> List[Dict[str, Any]]:
    chat = _owner_only(db, user, session_id)
    prune_keys(db, chat)
    return grants.shares_on(db, KIND, chat.id, owner_id=owner_id_of(chat))


def unshare(db, user: str, session_id: Any, share_id: str) -> None:
    chat = _owner_only(db, user, session_id)
    row = grants.live_grant(db, share_id)
    if row is None or row.kind != KIND or row.ref != chat.id or row.owner_id != owner_id_of(chat):
        raise AccessRefused("There is no such share of this chat.", 404)
    grants.take_back(db, row, by=user)


def chat_gone(db, chat, by: Optional[str] = None) -> int:
    """The chat was deleted: every share of it ends, each a row of the access
    audit. The caller commits."""
    if chat is None:
        return 0
    n = grants.take_back_all(db, KIND, chat.id, owner_id=owner_id_of(chat), by=by)
    label_crypto.drop_participant_keys(db, chat.id)
    return n


# ── a labeled chat, through the key wrapped for a person (`B2563`) ──────────

KEY_GONE = ("This chat is labeled, and its key isn't open to you here. Its owner can "
            "share it with you again.")


def labeled_history(db, chat, user: str) -> List[Dict[str, Any]]:
    """A labeled chat's messages as *user* reads them: loaded and opened
    through the copy of its key wrapped for them, and nothing else. Raises
    `AccessRefused` (423) when their copy does not open."""
    import json
    from core.database import ChatMessage as Row
    from core.session_manager import _message_timestamp_iso, _parse_msg_content
    me = account_id_of(user)
    out: List[Dict[str, Any]] = []
    with label_crypto.reading_as(me):
        try:
            label_crypto.chat_key_for(db, chat.id)
        except label_crypto.LabelKeyMissing:
            raise AccessRefused(KEY_GONE, 423)
        for row in db.query(Row).filter(Row.session_id == chat.id).order_by(Row.timestamp).all():
            if row.__dict__.get("_pv_unopened"):
                raise AccessRefused(KEY_GONE, 423)
            try:
                meta = json.loads(row.meta_data) if row.meta_data else {}
            except (TypeError, ValueError):
                meta = {}
            meta = meta if isinstance(meta, dict) else {}
            meta.setdefault("timestamp", _message_timestamp_iso(row.timestamp))
            out.append({"role": row.role, "content": _parse_msg_content(row.content), "metadata": meta})
    return out


def key_refusal(session_id: Any, user: Optional[str]) -> Optional[str]:
    """For a participant's turn: why it can't be written into this labeled
    chat (their key copy does not open), or None. Opens its own database
    session."""
    from core.database import Session as DbSession, SessionLocal
    db = SessionLocal()
    try:
        chat = db.query(DbSession).filter(DbSession.id == str(session_id)).first()
        if chat is None or not getattr(chat, "label_set", None):
            return None
        with label_crypto.reading_as(account_id_of(user)):
            try:
                label_crypto.chat_key_for(db, chat.id)
            except label_crypto.LabelKeyMissing:
                return KEY_GONE
        return None
    finally:
        db.close()


def audit_open(chat, role: str, user: str) -> bool:
    """One label-audit row each time someone other than its owner opens a
    labeled chat: who, which chat and its labels, never a word of it."""
    if chat is None or role == "owner" or not getattr(chat, "label_set", None):
        return False
    from src.events import record_label_audit
    from src.label_policy import parse_set
    return record_label_audit("participant_open", owner=getattr(chat, "owner", None),
                              session_id=chat.id, labels=parse_set(chat.label_set), actor=user,
                              detail={"role": role})


def forget_account(account_id: Optional[str]) -> int:
    """An erased account: every copy of a labeled chat's key wrapped for it
    goes, with the label keys that wrapped them. Answers how many copies."""
    from core.database import SessionLocal
    if not account_id:
        return 0
    db = SessionLocal()
    try:
        n = label_crypto.forget_participant(db, account_id)
        db.commit()
        return n
    finally:
        db.close()


# ── which model a guest turn may use ────────────────────────────────────────

def model_refusal(sess, user: Optional[str]) -> Optional[str]:
    """Why *user* can't send a turn on this chat's model, or None. The model
    must be on an endpoint the whole install shares, and no endpoint of the
    chat owner's own may answer at the same address (its key would be the one
    the chat holds)."""
    from core.database import ModelEndpoint, SessionLocal
    from routes.chat_helpers import _session_url_matches_endpoint
    url = (getattr(sess, "endpoint_url", "") or "").strip()
    if not url or not (getattr(sess, "model", "") or "").strip():
        return "This chat has no model yet. Its owner can pick one."
    owner = getattr(sess, "owner", None)
    db = SessionLocal()
    try:
        rows = [ep for ep in db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True).all()  # noqa: E712
                if _session_url_matches_endpoint(url, ep.base_url or "")]
    finally:
        db.close()
    shared = [ep for ep in rows if ep.owner is None]
    private = [ep for ep in rows if ep.owner is not None and ep.owner == owner]
    if not shared or private:
        return ("This chat runs on a model only its owner can use. They can switch it to one "
                "the whole install shares, then you can send.")
    return None


def tokens_of(metrics: Optional[Dict[str, Any]]) -> int:
    """A turn's tokens, every run of it (`accumulate_token_usage`'s count)."""
    metrics = metrics or {}
    runs = [r for r in metrics.get("earlier_runs") or [] if isinstance(r, dict)] + [metrics]
    total = 0
    for run in runs:
        for key in ("input_tokens", "output_tokens"):
            try:
                total += int(run.get(key) or 0)
            except (TypeError, ValueError):
                continue
    return total


# ── whose budget a turn spends ──────────────────────────────────────────────

def paying_group(db, chat, account_id: Optional[str]):
    """The group a participant reached the chat through, if they still are in
    it and it is open: its budget pays for their turns on paid models."""
    from core.database import Group
    from src.groups import groups_of
    if chat is None or not account_id:
        return None
    mine = set(groups_of(account_id))
    for g in grants.on(db, KIND, chat.id, owner_id=owner_id_of(chat)):
        if g.principal_kind == "group" and g.principal_id in mine:
            group = db.query(Group).filter(Group.id == g.principal_id, Group.archived_at.is_(None)).first()
            if group is not None:
                return group
    return None


def may_send(session_id: Any, user: Optional[str], endpoint_url: Optional[str]) -> Tuple[bool, str]:
    """Whether a participant's turn may go to this model, as far as the
    group that pays for it is concerned. A local model always may."""
    from core.database import Session as DbSession, SessionLocal
    from src.apollo.budget import billed
    from src.group_budget import room
    if not billed(endpoint_url):
        return True, ""
    db = SessionLocal()
    try:
        chat = db.query(DbSession).filter(DbSession.id == str(session_id)).first()
        group = paying_group(db, chat, account_id_of(user))
        return room(db, group) if group is not None else (True, "")
    finally:
        db.close()


def charge(session_id: Any, user: Optional[str], endpoint_url: Optional[str], tokens: int) -> int:
    """Log a participant's turn on a paid model to them, against the group
    that pays for it. Returns the tokens logged (0 for the owner's own turn,
    a local model, or no paying group)."""
    from core.database import GroupSpend, Session as DbSession, SessionLocal
    from src.apollo.budget import billed
    if not tokens or not user or not billed(endpoint_url):
        return 0
    db = SessionLocal()
    try:
        chat = db.query(DbSession).filter(DbSession.id == str(session_id)).first()
        me = account_id_of(user)
        if chat is None or not me or me == owner_id_of(chat):
            return 0
        group = paying_group(db, chat, me)
        if group is None:
            return 0
        db.add(GroupSpend(group_id=group.id, account_id=me, tokens=int(tokens), source="chat", ref=chat.id))
        db.commit()
        return int(tokens)
    except Exception:
        db.rollback()
        return 0
    finally:
        db.close()


# ── an account's export ─────────────────────────────────────────────────────

def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """For a person's own export: what they wrote in other people's chats,
    which stays there when they go (as a comment on someone's document
    does)."""
    from core.database import ChatMessage, Session as DbSession, SessionLocal
    if not account_id:
        return []
    db = SessionLocal()
    try:
        rows = (db.query(ChatMessage, DbSession)
                .join(DbSession, DbSession.id == ChatMessage.session_id)
                .filter(ChatMessage.author_id == account_id)
                .order_by(ChatMessage.timestamp).all())
        out: Dict[str, Dict[str, Any]] = {}
        for msg, chat in rows:
            if owner_id_of(chat) == account_id or getattr(chat, "label_set", None):
                # A chat labeled after they left keeps its words sealed.
                continue
            item = out.setdefault(chat.id, {"chat_id": chat.id, "title": chat.name or "Untitled chat",
                                            "owner": grants.name_of(owner_id_of(chat)) or "Former member",
                                            "messages": []})
            item["messages"].append({"text": msg.content,
                                     "at": msg.timestamp.isoformat() + "Z" if msg.timestamp else None})
        return list(out.values())
    finally:
        db.close()
