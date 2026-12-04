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

Phase 2 (`B2406`-`B2408`): the model's tag pass writes through
:func:`apply_model_ops`, which drops anything that touches a pinned tag and
writes the refusal into the history; :func:`vocabulary` is what the pass is
told to reuse; :func:`history` is what the tag history sheet reads; and
:func:`sync_memories` keeps the tags a chat's memories carry in step with it.
"""
from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
import json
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
#: The actor of a change the tag pass made is ``model:<model id>``.
MODEL = "model"
#: Most tags the model keeps on one chat (`tag_model_max`). The person's own
#: are not counted: the model never touches them.
MAX_MODEL_TAGS = 5
#: The history's word for a change the model asked for and was not allowed.
REFUSED = "refuse"
#: The three things the tag pass may ask for.
MODEL_OPS = ("add", "rename", "drop")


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


class _Seal:
    """`B2412`. How a labeled chat's tags are kept: the words sealed with
    the chat's key, the slug a keyed hash of the word, so the database holds
    no word of a labeled chat's tags. An unlabeled chat has no seal."""

    def __init__(self, session_id: str, label_set: str, key: bytes):
        self.session_id, self.label_set, self.key = session_id, label_set, key

    def _aad(self, what: str) -> str:
        return f"pantheon-tag|{self.session_id}|{self.label_set}|{what}"

    def slug(self, slug: str) -> str:
        from src.label_crypto import keyed_hash
        return keyed_hash(self.key, slug)

    def box(self, value, what: str) -> str:
        from src.label_crypto import seal
        return seal(json.dumps(value), self.key, self._aad(what))

    def unbox(self, blob, what: str):
        from src.label_crypto import open_sealed
        return json.loads(open_sealed(blob, self.key, self._aad(what)))


def _seal_of(db, chat) -> Optional[_Seal]:
    if not getattr(chat, "label_set", None):
        return None
    from src.label_crypto import LabelKeyMissing, chat_key_for
    try:
        label_set, key = chat_key_for(db, chat.id)
    except LabelKeyMissing:
        raise TagRefused("This chat's label key is not available here, so its tags cannot change.", 423)
    return _Seal(chat.id, label_set, key)


def seal_for(session_id: str, label_set: Optional[str], key: Optional[bytes]) -> Optional[_Seal]:
    """The seal a chat's tags are kept under for *label_set* and *key*, or
    None for an unlabeled chat."""
    return _Seal(session_id, label_set, key) if label_set and key else None


def reseal(db, session_id: str, old: Optional[_Seal], new: Optional[_Seal]) -> int:
    """`B2421`. When a chat's labels change, keep its tags and their history
    under the new seal: sealed with the new key and its label set, or plain
    again when the last label comes off. In the caller's transaction; returns
    how many rows were rewritten."""
    n = 0
    for row in db.query(ChatTag).filter(ChatTag.session_id == session_id).all():
        display = _display(row, old)
        if display == "(sealed)":
            raise TagRefused("This chat's tags do not open with its key, so its labels cannot change.", 423)
        plain = slugify(display) or row.slug
        row.slug = _stored_slug(new, plain)
        row.display = "" if new else display
        row.sealed_display = new.box(display, "display") if new else None
        n += 1
    for ev in db.query(ChatTagEvent).filter(ChatTagEvent.session_id == session_id).all():
        if ev.sealed_detail:
            try:
                detail = old.unbox(ev.sealed_detail, "event") if old else {}
            except Exception:
                detail = {}
            old_words, new_words = detail.get("old"), detail.get("new")
            reason = detail.get("reason")
            old_plain = slugify(old_words) if old_words else None
            new_plain = slugify(new_words) if new_words else None
        else:
            old_words, new_words, reason = ev.old_slug, ev.new_slug, ev.reason
            old_plain, new_plain = ev.old_slug, ev.new_slug
        if new is not None:
            ev.sealed_detail = new.box({"old": old_words, "new": new_words, "reason": reason}, "event")
            ev.reason = None
            ev.old_slug = new.slug(old_plain) if old_plain else None
            ev.new_slug = new.slug(new_plain) if new_plain else None
        else:
            ev.sealed_detail = None
            ev.reason = reason
            ev.old_slug, ev.new_slug = old_plain, new_plain
        n += 1
    return n


def _stored_slug(seal: Optional[_Seal], slug: str) -> str:
    return seal.slug(slug) if seal else slug


def _record(db, *, owner, session_id, action, old_slug=None, new_slug=None,
            actor=USER, reason=None, seal: Optional[_Seal] = None,
            old_display=None, new_display=None) -> None:
    reason = (reason or None) and str(reason)[:280]
    sealed_detail = None
    if seal is not None:
        sealed_detail = seal.box({"old": old_display, "new": new_display,
                                  "reason": reason}, "event")
        reason = None
    db.add(ChatTagEvent(session_id=session_id, owner=owner, action=action,
                        old_slug=old_slug, new_slug=new_slug, actor=actor,
                        reason=reason, sealed_detail=sealed_detail))


def _display(row: ChatTag, seal: Optional[_Seal]) -> str:
    if row.sealed_display and seal is not None:
        try:
            return str(seal.unbox(row.sealed_display, "display"))
        except Exception:
            return "(sealed)"
    return row.display if not row.sealed_display else "(sealed)"


def _tag(row: ChatTag, seal: Optional[_Seal] = None) -> Tag:
    return Tag(row.slug, _display(row, seal), row.source or USER, bool(row.pinned))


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
    seals: dict[str, Optional[_Seal]] = {}
    for row in q.order_by(ChatTag.created_at, ChatTag.slug).all():
        seal = None
        if row.sealed_display:
            if row.session_id not in seals:
                chat = db.query(DbSession).filter(DbSession.id == row.session_id).first()
                try:
                    seals[row.session_id] = _seal_of(db, chat) if chat else None
                except TagRefused:
                    seals[row.session_id] = None
            seal = seals[row.session_id]
        out.setdefault(row.session_id, []).append(_tag(row, seal).as_dict())
    return out


def add(db, owner: Optional[str], session_id: str, text: str, *,
        actor: str = USER, reason: Optional[str] = None) -> Tag:
    """Put a tag on a chat. A person's tag is pinned; a model's is not. Adding
    a tag the chat already has changes nothing, except that the person adding
    the model's tag pins it."""
    chat = _owned_chat(db, owner, session_id)
    seal = _seal_of(db, chat)
    display = clean_display(text)
    slug = slugify(display)
    if not slug:
        raise TagRefused("A tag needs a letter or a digit.")
    slug = _stored_slug(seal, slug)
    existing = (db.query(ChatTag)
                .filter(ChatTag.session_id == session_id, ChatTag.slug == slug).first())
    if existing is not None:
        if actor == USER and not existing.pinned:
            existing.pinned = True
            _record(db, owner=chat.owner, session_id=session_id, action="pin",
                    old_slug=slug, new_slug=slug, actor=actor, reason=reason,
                    seal=seal, old_display=display, new_display=display)
            db.commit()
        return _tag(existing, seal)
    count = db.query(func.count(ChatTag.id)).filter(ChatTag.session_id == session_id).scalar() or 0
    if count >= MAX_TAGS_PER_CHAT:
        raise TagRefused(f"A chat holds at most {MAX_TAGS_PER_CHAT} tags.")
    row = ChatTag(session_id=session_id, owner=chat.owner, slug=slug,
                  display="" if seal else display,
                  sealed_display=seal.box(display, "display") if seal else None,
                  source=USER if actor == USER else "model", pinned=(actor == USER))
    db.add(row)
    _record(db, owner=chat.owner, session_id=session_id, action="add",
            new_slug=slug, actor=actor, reason=reason, seal=seal, new_display=display)
    db.commit()
    return _tag(row, seal)


def rename(db, owner: Optional[str], session_id: str, slug: str, text: str, *,
           actor: str = USER, reason: Optional[str] = None) -> Tag:
    """Change a tag's words on one chat. Renaming onto a tag the chat already
    has folds the two into that one."""
    chat = _owned_chat(db, owner, session_id)
    seal = _seal_of(db, chat)
    row = _find(db, session_id, slug)
    _guard_model(row, actor)
    old_display = _display(row, seal)
    display = clean_display(text)
    new_slug = slugify(display)
    if not new_slug:
        raise TagRefused("A tag needs a letter or a digit.")
    new_slug = _stored_slug(seal, new_slug)
    if new_slug == row.slug and display == old_display:
        return _tag(row, seal)
    other = None
    if new_slug != row.slug:
        other = (db.query(ChatTag)
                 .filter(ChatTag.session_id == session_id, ChatTag.slug == new_slug).first())
    if other is not None:
        other.pinned = bool(other.pinned or row.pinned or actor == USER)
        db.delete(row)
        kept = other
    else:
        row.slug = new_slug
        row.display = "" if seal else display
        row.sealed_display = seal.box(display, "display") if seal else None
        if actor == USER:
            row.pinned = True
        kept = row
    _record(db, owner=chat.owner, session_id=session_id, action="rename",
            old_slug=slug, new_slug=new_slug, actor=actor, reason=reason,
            seal=seal, old_display=old_display, new_display=display)
    db.commit()
    return _tag(kept, seal)


def remove(db, owner: Optional[str], session_id: str, slug: str, *,
           actor: str = USER, reason: Optional[str] = None) -> None:
    """Take a tag off a chat."""
    chat = _owned_chat(db, owner, session_id)
    seal = _seal_of(db, chat)
    row = _find(db, session_id, slug)
    _guard_model(row, actor)
    old_display = _display(row, seal)
    db.delete(row)
    _record(db, owner=chat.owner, session_id=session_id, action="drop",
            old_slug=slug, actor=actor, reason=reason, seal=seal, old_display=old_display)
    db.commit()


def set_pinned(db, owner: Optional[str], session_id: str, slug: str, pinned: bool) -> Tag:
    """Pin a tag (the model leaves it alone) or unpin it. Only the person does
    this."""
    chat = _owned_chat(db, owner, session_id)
    seal = _seal_of(db, chat)
    row = _find(db, session_id, slug)
    if bool(row.pinned) != bool(pinned):
        row.pinned = bool(pinned)
        shown = _display(row, seal)
        _record(db, owner=chat.owner, session_id=session_id,
                action="pin" if pinned else "unpin", old_slug=slug, new_slug=slug,
                seal=seal, old_display=shown, new_display=shown)
        db.commit()
    return _tag(row, seal)


def forget_chat(db, session_id: str) -> None:
    """A deleted chat takes its tags and its tag history with it. The caller
    commits."""
    db.query(ChatTag).filter(ChatTag.session_id == session_id).delete(synchronize_session=False)
    db.query(ChatTagEvent).filter(ChatTagEvent.session_id == session_id).delete(synchronize_session=False)


# ── phase 2: what the tag pass reads and writes (`B2406`-`B2408`) ───────────


def vocabulary(db, owner: Optional[str], limit: int = 50) -> list[dict]:
    """The person's tags across their chats, most used first:
    ``[{slug, display, count}]``. The tag pass is shown this and told to
    reuse it, so the same subject gets the same tag on every chat."""
    q = (db.query(ChatTag.slug, func.min(ChatTag.display), func.count(ChatTag.id))
         .filter(ChatTag.sealed_display.is_(None))   # `B2412`: never a labeled chat's
         .group_by(ChatTag.slug))
    if owner is not None:
        q = q.filter(ChatTag.owner == owner)
    rows = q.order_by(func.count(ChatTag.id).desc(), ChatTag.slug).limit(max(int(limit), 0)).all()
    return [{"slug": slug, "display": display, "count": int(count)} for slug, display, count in rows]


def history(db, owner: Optional[str], session_id: str, limit: int = 200) -> list[dict]:
    """A chat's tag history, newest first: every add, rename, drop, pin,
    unpin and refusal, with who made it and the model's reason."""
    chat = _owned_chat(db, owner, session_id)
    seal = _seal_of(db, chat)
    rows = (db.query(ChatTagEvent)
            .filter(ChatTagEvent.session_id == session_id)
            .order_by(ChatTagEvent.ts.desc(), ChatTagEvent.id.desc())
            .limit(max(int(limit), 1)).all())
    out = []
    for r in rows:
        old, new, reason = r.old_slug, r.new_slug, r.reason
        if r.sealed_detail:
            # A labeled chat's change: its words come back from the seal.
            try:
                detail = seal.unbox(r.sealed_detail, "event") if seal else {}
            except Exception:
                detail = {}
            old = detail.get("old") or ("(sealed)" if r.old_slug else None)
            new = detail.get("new") or ("(sealed)" if r.new_slug else None)
            reason = detail.get("reason")
        out.append({"action": r.action, "old_slug": old, "new_slug": new,
                    "actor": r.actor, "reason": reason,
                    "ts": r.ts.isoformat() + "Z" if r.ts else None})
    return out


def parse_model_ops(raw) -> list[dict]:
    """The tag pass's answer, held to its schema, or ``ValueError``.

    The answer is ``{"ops": [{"op": "add"|"rename"|"drop", "slug": str,
    "to": str (rename only), "reason": str}]}``. Text around one JSON object
    (a model that explains itself) is tolerated; anything else is not, and an
    op that breaks the schema fails the whole answer rather than half of it.
    """
    if isinstance(raw, (dict, list)):
        data = raw
    else:
        text = str(raw or "").strip()
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("the answer holds no JSON object")
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError as e:
            raise ValueError(f"the answer is not JSON: {e}") from e
    if not isinstance(data, dict) or not isinstance(data.get("ops"), list):
        raise ValueError("the answer has no ops list")
    ops = []
    for item in data["ops"][:2 * MAX_TAGS_PER_CHAT]:
        if not isinstance(item, dict):
            raise ValueError("an op is not an object")
        op = item.get("op")
        if op not in MODEL_OPS:
            raise ValueError(f"unknown op {op!r}")
        slug = item.get("slug")
        if not isinstance(slug, str) or not slugify(clean_display(slug)):
            raise ValueError("an op has no tag")
        to = item.get("to")
        if op == "rename" and (not isinstance(to, str) or not slugify(clean_display(to))):
            raise ValueError("a rename has no new name")
        reason = item.get("reason")
        if reason is not None and not isinstance(reason, str):
            raise ValueError("a reason is not text")
        ops.append({"op": op, "slug": slug, "to": to if op == "rename" else None,
                    "reason": (reason or "").strip()[:280] or None})
    return ops


def parse_label_ops(raw) -> dict:
    """`B2422`. The labels the tag pass asks to add, and anything in its
    answer that asks to take a label off.

    The model may only raise: ``"label_add": ["health", ...]`` is the one
    label field it has. Any other field naming labels (``label_remove``,
    ``labels: {"remove": ...}``, an op such as ``unlabel``) is a lowering
    attempt, which nothing a model reads should ever produce, so it is
    reported for the audit, never carried out. Returns ``{"add": [...],
    "lower": [...]}``; an answer that is not JSON gives two empty lists."""
    data = raw
    if not isinstance(raw, (dict, list)):
        text = str(raw or "").strip()
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return {"add": [], "lower": []}
        try:
            data = json.loads(text[start:end + 1])
        except json.JSONDecodeError:
            return {"add": [], "lower": []}
    if not isinstance(data, dict):
        return {"add": [], "lower": []}
    from src.label_policy import label_key
    adds, lower = [], []
    for k, v in data.items():
        name = str(k).lower()
        if name == "label_add":
            for item in (v if isinstance(v, list) else [v])[:10]:
                key = label_key(item) if isinstance(item, str) else ""
                if key and key not in adds:
                    adds.append(key)
        elif "label" in name:
            lower.append(name[:40])
    for item in data.get("ops") or []:
        if isinstance(item, dict) and "label" in str(item.get("op", "")).lower():
            lower.append(str(item.get("op"))[:40])
    return {"add": adds, "lower": lower}


def apply_model_ops(db, owner: Optional[str], session_id: str, ops: list[dict], *,
                    model_id: str = "", max_model_tags: int = MAX_MODEL_TAGS) -> dict:
    """Carry out the tag pass's ops on one chat, as the model.

    * An op on a pinned tag (the person's) is not carried out; it is written
      into the history as refused, with the model's reason, so the person can
      see what was asked.
    * A new tag spelled like one the person already uses takes that tag's
      words, so the model reuses the vocabulary rather than inventing a near
      twin of it.
    * The model keeps at most ``max_model_tags`` of its own tags on a chat.
    * An op on a tag the chat does not carry is skipped.

    Returns ``{"applied": [...], "refused": [...], "skipped": [...]}``.
    """
    actor = f"{MODEL}:{model_id}" if model_id else MODEL
    chat = _owned_chat(db, owner, session_id)
    out = {"applied": [], "refused": [], "skipped": []}
    if getattr(chat, "label_set", None):
        # `B2412`. The model does not tag a labeled chat until the route
        # guard holds its tag pass to the chat's labels (`labels-2`).
        out["skipped"] = list(ops)
        return out
    known = {v["slug"]: v["display"] for v in vocabulary(db, chat.owner, limit=500)}

    def _refuse(op, slug, why):
        _record(db, owner=chat.owner, session_id=session_id, action=REFUSED,
                old_slug=slug, new_slug=None, actor=actor,
                reason=(f"{op['op']}: {why}" + (f" ({op['reason']})" if op.get("reason") else "")))
        db.commit()
        out["refused"].append({**op, "why": why})

    for op in ops:
        slug = slugify(clean_display(op["slug"]))
        current = (db.query(ChatTag)
                   .filter(ChatTag.session_id == session_id, ChatTag.slug == slug).first())
        if op["op"] == "add":
            if current is not None:
                out["skipped"].append(op)
                continue
            mine = (db.query(func.count(ChatTag.id))
                    .filter(ChatTag.session_id == session_id, ChatTag.pinned.is_(False)).scalar() or 0)
            if mine >= max_model_tags:
                _refuse(op, slug, f"the model keeps at most {max_model_tags} tags on a chat")
                continue
            try:
                add(db, owner, session_id, known.get(slug, op["slug"]), actor=actor, reason=op["reason"])
            except TagRefused as refused:
                db.rollback()
                _refuse(op, slug, refused.sentence)
                continue
            out["applied"].append(op)
            continue
        if current is None:
            out["skipped"].append(op)
            continue
        if current.pinned:
            _refuse(op, slug, "the person set this tag, so only they change it")
            continue
        if op["op"] == "drop":
            remove(db, owner, session_id, slug, actor=actor, reason=op["reason"])
        else:
            to = slugify(clean_display(op["to"]))
            rename(db, owner, session_id, slug, known.get(to, op["to"]), actor=actor, reason=op["reason"])
        out["applied"].append(op)
    return out


def sync_memories(memory_manager, owner: Optional[str], session_id: str, slugs: list[str]) -> int:
    """Give every memory that came from this chat the chat's tags as they
    now stand. Returns how many memories changed. A store that cannot be read
    is left alone (``MemoryStoreUnreadable`` propagates to the caller, which
    logs it): rewriting it from an empty view would lose every memory."""
    if memory_manager is None or not session_id:
        return 0
    wanted = sorted(set(slugs or []))
    entries = memory_manager.load_all_for_update()
    changed = 0
    for entry in entries:
        if entry.get("session_id") != session_id:
            continue
        if owner is not None and entry.get("owner") not in (owner, None):
            continue
        if sorted(entry.get("tags") or []) != wanted:
            entry["tags"] = list(wanted)
            changed += 1
    if changed:
        memory_manager.save(entries)
    return changed


def slugs_for(db, owner: Optional[str], session_id: str) -> list[str]:
    """The chat's tag slugs, in the order they were added."""
    return [t["slug"] for t in tags_for(db, owner, [session_id]).get(session_id, [])]
