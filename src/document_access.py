# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2557` · A document shared with people and groups, and who may do what.

Team collaboration plan, phase 6 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*). A document was its owner's alone: every
route answered *not found* to anyone else, its comments were the owner's
notes to themselves, and a version said `ai` or `user`, never who. Now its
owner shares it, by name or with a group they are in, as one of three roles:

* **viewer** reads it, its versions and its comments;
* **commenter** also comments and replies, with `@name` mentions;
* **editor** also changes its words and restores a version.

What is still the owner's alone: its name, folder, archive and delete, its
chat, the assistant's work on it, its PDF source and its pictures, and who it
is shared with. The shares are grants (`src/access.py`, kind `document`), so
the access review, the audit, an export and an erase cover them as they cover
a board's. A document someone cannot reach is *not found*, the same answer as
one that does not exist (control C32).

Comments are by their author now (`DocumentComment.author`), threaded one
level deep (`reply_to`), and a version records whose save it was
(`DocumentVersion.author_id`). An edit made from an old copy is refused with
the newer one, as a note's is (`B2490`), so two editors never quietly write
over each other.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any, Dict, List, Optional

from src import access as grants
from src.design_access import AccessRefused
from src.owner_ids import account_id_of, owns

KIND = "document"
ROLES = ("viewer", "commenter", "editor")
RANK = {"viewer": 1, "commenter": 2, "editor": 3, "owner": 4}
SHARES_MAX = 50
NOT_FOUND = "Document not found"


@dataclass(frozen=True)
class DocAccess:
    doc: Any
    role: str
    user: str

    @property
    def mine(self) -> bool:
        return self.role == "owner"

    def at_least(self, role: str) -> bool:
        return RANK.get(self.role, 0) >= RANK[role]


def owner_id_of(doc) -> Optional[str]:
    return getattr(doc, "owner_id", None) or account_id_of(getattr(doc, "owner", None))


def _doc_role(role: Optional[str]) -> Optional[str]:
    """A grant's role in a document's words: a manager edits."""
    if role is None:
        return None
    return "editor" if grants.RANK.get(role, 0) >= grants.RANK["editor"] else role


def _legacy_owner(db, doc, user: str) -> bool:
    """A document from before documents had an owner: its chat's."""
    from core.database import Session as DbSession
    if not doc.session_id:
        return False
    s = db.query(DbSession).filter(DbSession.id == doc.session_id).first()
    return bool(s and s.owner == user)


def role_of(db, doc, user: Optional[str]) -> Optional[str]:
    """`owner`, a shared role, or None."""
    if not user:
        return None
    if doc.owner is None:
        return "owner" if _legacy_owner(db, doc, user) else None
    if owns(doc, user):
        return "owner"
    if not doc.is_active:
        return None
    return _doc_role(grants.resolve(db, account_id_of(user), KIND, doc.id, owner_id=owner_id_of(doc)))


def document_access(db, user: Optional[str], doc_id: Any, at_least: str = "viewer") -> DocAccess:
    """The caller's own document, or one shared with them at `at_least` or
    higher. Anything else is a 404; a sharer short of the role, a 403."""
    from core.database import Document
    if user is None:
        raise AccessRefused("Authentication required", 403)
    doc = db.query(Document).filter(Document.id == str(doc_id)).first()
    role = role_of(db, doc, user) if doc is not None else None
    if role is None:
        raise AccessRefused(NOT_FOUND, 404)
    return need(DocAccess(doc, role, user), at_least)


def need(access: DocAccess, at_least: str) -> DocAccess:
    if access.at_least(at_least):
        return access
    owner = access.doc.owner
    if at_least == "owner":
        raise AccessRefused(f"Only {owner}, whose document it is, can do that.", 403)
    if at_least == "commenter":
        raise AccessRefused(f"You can read this document, not comment on it: {owner} shared it with you "
                            f"as a viewer.", 403)
    can = "read and comment on" if access.role == "commenter" else "read"
    raise AccessRefused(f"You can {can} this document, not change it: {owner} shared it with you as a "
                        f"{access.role}. Ask them to make you an editor.", 403)


def shared_view(access: DocAccess) -> Optional[Dict[str, Any]]:
    """What a document's page says about whose it is: nothing on your own."""
    if access.mine:
        return None
    return {"owner": access.doc.owner, "role": access.role}


# ── sharing ─────────────────────────────────────────────────────────────────

def _clean_role(raw: Any) -> str:
    role = str(raw or "").strip().lower()
    if role not in ROLES:
        raise AccessRefused("“role” is viewer, commenter or editor.")
    return role


def share(db, access: DocAccess, body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Share with a person or a group, or change their role. The owner's
    only. Adds the row; the caller commits."""
    need(access, "owner")
    try:
        kind, principal = grants.principal_of(access.user, body)
        grants.give(db, kind=KIND, ref=access.doc.id, owner_id=owner_id_of(access.doc),
                    principal_kind=kind, principal_id=principal, role=_clean_role(body.get("role")),
                    by=access.user, label=(access.doc.title or "Untitled")[:120], cap=SHARES_MAX)
    except grants.GrantRefused as e:
        raise AccessRefused(e.sentence, e.status)
    db.flush()
    return shares(db, access)


def shares(db, access: DocAccess) -> List[Dict[str, Any]]:
    need(access, "owner")
    return grants.shares_on(db, KIND, access.doc.id, owner_id=owner_id_of(access.doc))


def unshare(db, access: DocAccess, share_id: str) -> None:
    need(access, "owner")
    row = grants.live_grant(db, share_id)
    if row is None or row.kind != KIND or row.ref != access.doc.id or row.owner_id != owner_id_of(access.doc):
        raise AccessRefused("There is no such share of this document.", 404)
    grants.take_back(db, row, by=access.user)


def gone(db, doc, by: Optional[str]) -> int:
    """The document was deleted: every share of it ends, each a row of the
    access audit. The caller commits."""
    return grants.take_back_all(db, KIND, doc.id, owner_id=owner_id_of(doc), by=by)


def shared_with(db, user: Optional[str]) -> List[Dict[str, Any]]:
    """*Shared with you*: every live, unarchived document someone shared with
    the caller, newest change first."""
    from core.database import Document
    me = account_id_of(user) if user else None
    if not me:
        return []
    refs: Dict[str, Any] = {}
    for g in grants.reaching(db, me, (KIND,)):
        refs.setdefault(g.ref, g)
    if not refs:
        return []
    out = []
    for d in (db.query(Document).filter(Document.id.in_(list(refs)), Document.is_active == True)  # noqa: E712
              .order_by(Document.updated_at.desc()).all()):
        if getattr(d, "archived", False) or owner_id_of(d) != refs[d.id].owner_id:
            continue
        role = role_of(db, d, user)
        if role is None or role == "owner":
            continue
        out.append({"id": d.id, "title": d.title or "Untitled", "language": d.language,
                    "owner": d.owner, "role": role,
                    "updated_at": (d.updated_at.isoformat() + "Z") if d.updated_at else None})
    return out


# ── versions ────────────────────────────────────────────────────────────────

def version_author(version) -> Optional[str]:
    """Whose save a version was: a name, "Former member" for an erased
    account, None before versions recorded it."""
    aid = getattr(version, "author_id", None)
    if not aid:
        return None
    from src.account_data import FORMER_MEMBER
    return grants.name_of(aid) or FORMER_MEMBER


def may_coalesce(version, author_id: Optional[str]) -> bool:
    """An autosave folds into the last version only when it was the same
    person's: two editors' saves stay two versions."""
    return (getattr(version, "author_id", None) or None) == (author_id or None)


def base_is_current(doc, base: Optional[str]) -> bool:
    """Whether the document still has the words the editor opened. No base
    (an older page, the assistant, a checkpoint) is always current."""
    return base is None or (doc.current_content or "") == base


def new_uploads(before: Optional[str], after: Optional[str]) -> List[str]:
    """Upload ids `after` refers to that `before` did not."""
    from src.upload_handler import extract_internal_upload_ids
    return sorted(set(extract_internal_upload_ids(after or "")) - set(extract_internal_upload_ids(before or "")))


def check_editor_content(access: DocAccess, incoming: str) -> None:
    """An editor changes words. A picture or a PDF the document is drawn from
    is added by its owner: an upload is its uploader's, so one an editor
    added would not open for the owner or anyone else."""
    if access.mine:
        return
    from src.pdf_form_doc import find_source_upload_id
    if find_source_upload_id(incoming or "") != find_source_upload_id(access.doc.current_content or ""):
        raise AccessRefused(f"Only {access.doc.owner} can change the PDF this document is made from.", 403)
    if new_uploads(access.doc.current_content, incoming):
        raise AccessRefused(f"Pictures and files in a shared document are added by its owner, "
                            f"{access.doc.owner}. Your words can still be saved without them.", 403)


# ── comments ────────────────────────────────────────────────────────────────

def _can_reach(db, doc, name: Optional[str]) -> bool:
    return bool(name) and role_of(db, doc, name) is not None


def comment_view(db, access: DocAccess, c, *, reach: Optional[Dict[str, bool]] = None) -> Dict[str, Any]:
    """One comment as the reader sees it: its words, who wrote it, whether
    that person can still open the document (a name shown grayed when they
    cannot) and what the reader may do with it."""
    from src import document_comments as dc
    author = c.author or c.owner
    if reach is not None and author not in reach:
        reach[author] = _can_reach(db, access.doc, author)
    from src.account_data import FORMER_MEMBER
    left = author != FORMER_MEMBER and not (reach[author] if reach is not None else _can_reach(db, access.doc, author))
    yours = author == access.user
    return {**dc.summary(c), "author": author, "author_left": left, "reply_to": c.reply_to,
            "yours": yours,
            "may_edit": yours,
            "may_resolve": not c.reply_to and (yours or access.at_least("editor")),
            "may_delete": yours or access.mine,
            "may_reply": access.at_least("commenter") and not c.reply_to}


def list_comments(db, access: DocAccess) -> List[Dict[str, Any]]:
    """Every comment, open threads first in the order their words come, each
    thread's replies right after it, oldest first."""
    from core.database import DocumentComment
    from src import document_comments as dc
    rows = db.query(DocumentComment).filter(DocumentComment.document_id == access.doc.id).all()
    roots = dc.ordered([r for r in rows if not r.reply_to])
    replies: Dict[str, List[Any]] = {}
    for r in rows:
        if r.reply_to:
            replies.setdefault(r.reply_to, []).append(r)
    reach: Dict[str, bool] = {}
    out = []
    for root in roots:
        out.append(comment_view(db, access, root, reach=reach))
        for r in sorted(replies.get(root.id, []), key=lambda x: x.created_at or 0):
            out.append(comment_view(db, access, r, reach=reach))
    return out


def _find(db, access: DocAccess, comment_id: str):
    from core.database import DocumentComment
    c = (db.query(DocumentComment)
         .filter(DocumentComment.id == str(comment_id), DocumentComment.document_id == access.doc.id).first())
    if c is None:
        raise AccessRefused("Comment not found", 404)
    return c


def create_comment(db, access: DocAccess, *, body: Any, quote: Any = None, prefix: Any = None,
                   position: Any = None, reply_to: Optional[str] = None):
    """A comment on some words, or a reply to one. Commenters and up. Adds the
    row and queues who hears of it; the caller commits."""
    from core.database import DocumentComment
    from src import document_comments as dc
    need(access, "commenter")
    try:
        text = dc.clean_body(body)
        if reply_to:
            root = _find(db, access, reply_to)
            if root.reply_to:
                root = _find(db, access, root.reply_to)
            anchor = {"quote": "", "prefix": "", "position": root.position or 0}
        else:
            root = None
            anchor = dc.clean_anchor(quote, prefix, position)
    except dc.CommentError as e:
        raise AccessRefused(str(e))
    row = DocumentComment(id=str(uuid.uuid4()), document_id=access.doc.id, owner=access.doc.owner,
                          author=access.user, body=text, resolved=False,
                          reply_to=root.id if root is not None else None, **anchor)
    db.add(row)
    _tell(db, access, row, root)
    return row


def update_comment(db, access: DocAccess, comment_id: str, *, body: Any = None, resolved: Any = None,
                   quote: Any = None, prefix: Any = None, position: Any = None):
    """New words are the author's; resolving a thread is its author's, an
    editor's or the owner's; a new place for its words is anyone's who can
    comment, since the editor only finds them again."""
    from src import document_comments as dc
    c = _find(db, access, comment_id)
    view = comment_view(db, access, c)
    try:
        if body is not None:
            if not view["may_edit"]:
                raise AccessRefused("Only the person who wrote a comment can change its words.", 403)
            c.body = dc.clean_body(body)
        if quote is not None and not c.reply_to:
            need(access, "commenter")
            anchor = dc.clean_anchor(quote, prefix if prefix is not None else c.prefix,
                                     position if position is not None else c.position)
            c.quote, c.prefix, c.position = anchor["quote"], anchor["prefix"], anchor["position"]
    except dc.CommentError as e:
        raise AccessRefused(str(e))
    if resolved is not None:
        if not view["may_resolve"]:
            raise AccessRefused("A thread is resolved by whoever started it, an editor or the "
                                "document's owner.", 403)
        c.resolved = bool(resolved)
    return c


def delete_comment(db, access: DocAccess, comment_id: str) -> None:
    """The author's, or the owner's. A thread goes with its replies."""
    from core.database import DocumentComment
    c = _find(db, access, comment_id)
    if not comment_view(db, access, c)["may_delete"]:
        raise AccessRefused("Only the person who wrote a comment, or the document's owner, can delete it.", 403)
    if not c.reply_to:
        db.query(DocumentComment).filter(DocumentComment.reply_to == c.id).delete(synchronize_session=False)
    db.delete(c)


def _tell(db, access: DocAccess, row, root) -> None:
    """Who hears of a comment, once each and never its writer: each person
    named with `@` who can open the document, then whoever started the thread
    it answers, then the document's owner."""
    from src import mentions, notifications
    doc = access.doc
    me = account_id_of(access.user)
    link = f"#/documents/{doc.id}"
    title = doc.title or "Untitled"
    subject = f"document:{doc.id}"
    told = set(mentions.mentioned(row.body, can_open=lambda name: _can_reach(db, doc, name)))
    if told:
        notifications.queue(db, told, kind="mention", actor_id=me, body=row.body, link=link, subject=subject,
                            title=f"{access.user} mentioned you on {title}"[:200])
    told.add(me)
    if root is not None:
        starter = root.author or root.owner
        sid = account_id_of(starter)
        if sid and sid not in told and _can_reach(db, doc, starter):
            notifications.queue(db, [sid], kind="comment", actor_id=me, body=row.body, link=link,
                                subject=subject, title=f"{access.user} replied to your comment on {title}"[:200])
            told.add(sid)
    owner = owner_id_of(doc)
    if owner and owner not in told:
        notifications.queue(db, [owner], kind="comment", actor_id=me, body=row.body, link=link, subject=subject,
                            title=f"{access.user} commented on your document {title}"[:200])


def counts(db, owner: Optional[str]) -> Dict[str, int]:
    """How many shares each of `owner`'s documents has, for the Library."""
    return grants.counts(db, KIND, account_id_of(owner)) if owner else {}

