# SPDX-License-Identifier: AGPL-3.0-or-later
"""Tags on a person's chats (`B2405`, phase 1 of the chat labels plan).

A tag is a short word or two on one chat: *taxes*, *house move*, *pantheon*.
Tags group the sidebar ("By tag") and, from phase 2, scope memory recall. This
module is the one place a tag is written, so every change lands in the chat's
tag history (``chat_tag_events``) the same way.

Rules held here, not in the routes:

* A tag belongs to its chat's owner. Every call takes the owner and refuses a
  chat that is not theirs, so one person's tags never name another's chats.
* A tag is stored by its ``slug`` (lowercase, words joined by ``-``) and shown
  by its ``display``. Two spellings of one tag on a chat are one tag.
* A tag the person adds is pinned. A pinned tag is the person's: the model's
  tag pass (phase 2) may not rename or drop it.
* A Nobody chat keeps nothing, so it takes no tags.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Optional

from sqlalchemy import func

from core.database import ChatTag, ChatTagEvent
from core.database import Session as DbSession

#: Longest tag a person or the model can write, in characters.
MAX_TAG_LENGTH = 40
#: Most tags one chat carries. A chat with more than this is not grouped by
#: them any more; it is described by them, which is what its title is for.
MAX_TAGS_PER_CHAT = 20

USER = "user"


class TagRefused(ValueError):
    """A tag change that is not allowed. ``status`` is the HTTP answer."""

    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


@dataclass(frozen=True)
class Tag:
    slug: str
    display: str
    source: str
    pinned: bool

    def as_dict(self) -> dict:
        return {"slug": self.slug, "display": self.display,
                "source": self.source, "pinned": self.pinned}


_SPACE = re.compile(r"[\s_]+")
_DROP = re.compile(r"[^\w\-]+", re.UNICODE)
_DASHES = re.compile(r"-{2,}")


def clean_display(text: str) -> str:
    """The tag as a person sees it: one line, single spaces, at most
    ``MAX_TAG_LENGTH`` characters. A leading ``#`` is dropped."""
    text = unicodedata.normalize("NFKC", str(text or ""))
    text = " ".join(text.split()).lstrip("#").strip()
    return text[:MAX_TAG_LENGTH].strip()


def slugify(text: str) -> str:
    """The tag as it is stored and compared: lowercase, words joined by ``-``,
    letters and digits of any script kept. ``"House Move"`` and
    ``"#house_move"`` are one tag, ``house-move``."""
    text = clean_display(text).casefold()
    text = _SPACE.sub("-", text)
    text = _DROP.sub("", text)
    text = _DASHES.sub("-", text).strip("-")
    return text[:MAX_TAG_LENGTH]


def _owned_chat(db, owner: Optional[str], session_id: str) -> DbSession:
    row = db.query(DbSession).filter(DbSession.id == session_id).first()
    if row is None or (owner is not None and row.owner != owner):
        raise TagRefused("That chat is gone.", 404)
    from src.nobody_mode import is_nobody_session_name
    if is_nobody_session_name(row.name):
        raise TagRefused("A Nobody chat keeps nothing, so it takes no tags.", 403)
    return row


def _record(db, *, owner, session_id, action, old_slug=None, new_slug=None,
            actor=USER, reason=None) -> None:
    db.add(ChatTagEvent(session_id=session_id, owner=owner, action=action,
                        old_slug=old_slug, new_slug=new_slug, actor=actor,
                        reason=(reason or None) and str(reason)[:280]))


def _tag(row: ChatTag) -> Tag:
    return Tag(row.slug, row.display, row.source or USER, bool(row.pinned))


def _find(db, session_id: str, slug: str) -> ChatTag:
    row = (db.query(ChatTag)
           .filter(ChatTag.session_id == session_id, ChatTag.slug == slug)
           .first())
    if row is None:
        raise TagRefused("That chat has no such tag.", 404)
    return row


def _guard_model(row: ChatTag, actor: str) -> None:
    if actor != USER and row.pinned:
        raise TagRefused("That tag was set by the person, so only they change it.", 403)


def tags_for(db, owner: Optional[str], session_ids: Iterable[str]) -> dict[str, list[dict]]:
    """Each chat's tags, in the order they were added, for the chats given.
    Only ``owner``'s tags are read (``None``: every owner's)."""
    ids = [s for s in session_ids if s]
    if not ids:
        return {}
    q = db.query(ChatTag).filter(ChatTag.session_id.in_(ids))
    if owner is not None:
        q = q.filter(ChatTag.owner == owner)
    out: dict[str, list[dict]] = {}
    for row in q.order_by(ChatTag.created_at, ChatTag.slug).all():
        out.setdefault(row.session_id, []).append(_tag(row).as_dict())
    return out


def add(db, owner: Optional[str], session_id: str, text: str, *,
        actor: str = USER, reason: Optional[str] = None) -> Tag:
    """Put a tag on a chat. A person's tag is pinned; a model's is not. Adding
    a tag the chat already has changes nothing, except that the person adding
    the model's tag pins it."""
    chat = _owned_chat(db, owner, session_id)
    display = clean_display(text)
    slug = slugify(display)
    if not slug:
        raise TagRefused("A tag needs a letter or a digit.")
    existing = (db.query(ChatTag)
                .filter(ChatTag.session_id == session_id, ChatTag.slug == slug).first())
    if existing is not None:
        if actor == USER and not existing.pinned:
            existing.pinned = True
            _record(db, owner=chat.owner, session_id=session_id, action="pin",
                    old_slug=slug, new_slug=slug, actor=actor, reason=reason)
            db.commit()
        return _tag(existing)
    count = db.query(func.count(ChatTag.id)).filter(ChatTag.session_id == session_id).scalar() or 0
    if count >= MAX_TAGS_PER_CHAT:
        raise TagRefused(f"A chat holds at most {MAX_TAGS_PER_CHAT} tags.")
    row = ChatTag(session_id=session_id, owner=chat.owner, slug=slug, display=display,
                  source=USER if actor == USER else "model", pinned=(actor == USER))
    db.add(row)
    _record(db, owner=chat.owner, session_id=session_id, action="add",
            new_slug=slug, actor=actor, reason=reason)
    db.commit()
    return _tag(row)


def rename(db, owner: Optional[str], session_id: str, slug: str, text: str, *,
           actor: str = USER, reason: Optional[str] = None) -> Tag:
    """Change a tag's words on one chat. Renaming onto a tag the chat already
    has folds the two into that one."""
    chat = _owned_chat(db, owner, session_id)
    row = _find(db, session_id, slug)
    _guard_model(row, actor)
    display = clean_display(text)
    new_slug = slugify(display)
    if not new_slug:
        raise TagRefused("A tag needs a letter or a digit.")
    if new_slug == row.slug and display == row.display:
        return _tag(row)
    other = None
    if new_slug != row.slug:
        other = (db.query(ChatTag)
                 .filter(ChatTag.session_id == session_id, ChatTag.slug == new_slug).first())
    if other is not None:
        other.pinned = bool(other.pinned or row.pinned or actor == USER)
        db.delete(row)
        kept = other
    else:
        row.slug, row.display = new_slug, display
        if actor == USER:
            row.pinned = True
        kept = row
    _record(db, owner=chat.owner, session_id=session_id, action="rename",
            old_slug=slug, new_slug=new_slug, actor=actor, reason=reason)
    db.commit()
    return _tag(kept)


def remove(db, owner: Optional[str], session_id: str, slug: str, *,
           actor: str = USER, reason: Optional[str] = None) -> None:
    """Take a tag off a chat."""
    chat = _owned_chat(db, owner, session_id)
    row = _find(db, session_id, slug)
    _guard_model(row, actor)
    db.delete(row)
    _record(db, owner=chat.owner, session_id=session_id, action="drop",
            old_slug=slug, actor=actor, reason=reason)
    db.commit()


def set_pinned(db, owner: Optional[str], session_id: str, slug: str, pinned: bool) -> Tag:
    """Pin a tag (the model leaves it alone) or unpin it. Only the person does
    this."""
    chat = _owned_chat(db, owner, session_id)
    row = _find(db, session_id, slug)
    if bool(row.pinned) != bool(pinned):
        row.pinned = bool(pinned)
        _record(db, owner=chat.owner, session_id=session_id,
                action="pin" if pinned else "unpin", old_slug=slug, new_slug=slug)
        db.commit()
    return _tag(row)


def forget_chat(db, session_id: str) -> None:
    """A deleted chat takes its tags and its tag history with it. The caller
    commits."""
    db.query(ChatTag).filter(ChatTag.session_id == session_id).delete(synchronize_session=False)
    db.query(ChatTagEvent).filter(ChatTagEvent.session_id == session_id).delete(synchronize_session=False)
