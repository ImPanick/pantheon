# SPDX-License-Identifier: AGPL-3.0-or-later
"""Cleanup helpers for images attached to chat sessions."""

from __future__ import annotations

import json
import logging
import os
import re
from pathlib import Path

from src.constants import GENERATED_IMAGES_DIR

logger = logging.getLogger(__name__)


def _database_models():
    """Import DB models at call time so early import stubs cannot stick here."""
    from core.database import ChatMessage, GalleryImage, SessionLocal

    return ChatMessage, GalleryImage, SessionLocal


def _generated_image_path_for_cleanup(filename: str) -> Path | None:
    if not isinstance(filename, str) or not filename:
        return None
    name = Path(filename).name
    if name != filename or name in {".", ".."}:
        return None
    root = Path(GENERATED_IMAGES_DIR).resolve()
    path = (root / name).resolve()
    try:
        if os.path.commonpath([str(root), str(path)]) != str(root):
            return None
    except Exception:
        return None
    return path


def _image_filename_from_url(url: str) -> str:
    if not isinstance(url, str) or not url:
        return ""
    match = re.search(r"/api/generated-image/([^?#/]+)", url)
    return match.group(1) if match else ""


def _add_tool_event_refs(raw, image_ids: set[str], filenames: set[str]) -> None:
    """Add the gallery ids and generated-image filenames one message's tool events name."""
    if not raw:
        return
    try:
        meta = json.loads(raw)
    except Exception:
        return
    events = meta.get("tool_events") if isinstance(meta, dict) else None
    if not isinstance(events, list):
        return
    for ev in events:
        if not isinstance(ev, dict):
            continue
        image_id = ev.get("image_id")
        if image_id:
            image_ids.add(str(image_id))
        filename = _image_filename_from_url(ev.get("image_url") or ev.get("url") or "")
        if filename:
            filenames.add(filename)


def session_image_refs(db, session_id: str) -> tuple[set[str], set[str]]:
    """Return gallery image ids and generated-image filenames referenced by a chat."""
    ChatMessage, GalleryImage, _ = _database_models()
    image_ids: set[str] = set()
    filenames: set[str] = set()

    rows = db.query(GalleryImage).filter(GalleryImage.session_id == session_id).all()
    for img in rows:
        if img.id:
            image_ids.add(str(img.id))
        if img.filename:
            filenames.add(str(img.filename))

    messages = (db.query(ChatMessage.meta_data)
                .filter(ChatMessage.session_id == session_id,
                        ChatMessage.sealed.isnot(True)).all())
    for row in messages:
        _add_tool_event_refs(getattr(row, "meta_data", None), image_ids, filenames)
    # `B2411`. A labeled chat's metadata is sealed: opened here, or its
    # pictures would outlive it.
    from src.label_crypto import iter_sealed_rows
    for _sid, _owner, _content, meta in iter_sealed_rows(db, session_id=session_id):
        _add_tool_event_refs(meta, image_ids, filenames)

    return image_ids, filenames


# SQLite reads an OR chain one level per term and refuses one past 1,000 levels,
# so the LIKE pre-filter in `_shown_by_another_chat` goes in slices this long.
_REFERENCE_LIKE_SLICE = 200


def _shown_by_another_chat(db, session_id: str, images) -> set[str]:
    """Ids of ``images`` that another chat still shows.

    `B1811`. A chat shows an image its tool events name when its owner is served
    that image: the image's own owner, or anyone for an image with no owner
    (`serve_generated_image`). A LIKE on the stored metadata finds the messages
    that might name one, and their parsed tool events decide, as the gallery's
    own delete does.
    """
    ChatMessage, _, _ = _database_models()
    from core.database import Session as DbSession
    from sqlalchemy import or_

    by_id = {str(img.id): img for img in images if img.id}
    by_file = {str(img.filename): img for img in images if img.filename}
    needles = sorted(set(by_id) | set(by_file))
    kept: set[str] = set()
    for start in range(0, len(needles), _REFERENCE_LIKE_SLICE):
        rows = (
            db.query(ChatMessage.meta_data, DbSession.owner)
            .join(DbSession, DbSession.id == ChatMessage.session_id)
            .filter(
                ChatMessage.session_id != session_id,
                ChatMessage.meta_data.isnot(None),
                or_(*[ChatMessage.meta_data.like(f"%{needle}%")
                      for needle in needles[start:start + _REFERENCE_LIKE_SLICE]]),
            )
            .all()
        )
        for raw, chat_owner in rows:
            ids: set[str] = set()
            files: set[str] = set()
            _add_tool_event_refs(raw, ids, files)
            named = [by_id.get(i) for i in ids] + [by_file.get(f) for f in files]
            for img in named:
                if img is not None and (img.owner is None or img.owner == chat_owner):
                    kept.add(img.id)
    # `B2411`. A labeled chat names a picture in sealed metadata, which no
    # LIKE finds: those rows are opened and read the same way.
    if needles:
        from src.label_crypto import iter_sealed_rows
        owners = {img.owner for img in images}
        for _sid, chat_owner, _content, raw in iter_sealed_rows(
                db, exclude_session=session_id, owners=owners):
            ids: set[str] = set()
            files: set[str] = set()
            _add_tool_event_refs(raw, ids, files)
            for img in [by_id.get(i) for i in ids] + [by_file.get(f) for f in files]:
                if img is not None and (img.owner is None or img.owner == chat_owner):
                    kept.add(img.id)
    return kept


def session_gallery_images(db, session_id: str) -> list:
    """The gallery images that go when this chat is deleted.

    `B1811`. A fork copies its source's tool events, and this selection once
    took every image a chat's events named, whoever owned it and whichever
    chat it belonged to, so deleting a fork deleted the original's pictures.
    Now it is the chat's own images and the ones its events name, but only the
    chat owner's or no one's (the built-in image_gen MCP server stamps no
    owner), only those that belong to no other chat, and none that another chat
    still shows. An image kept that way loses its chat link when the chat row
    goes (ondelete SET NULL), so the last chat that shows it takes it along.
    """
    _, GalleryImage, _ = _database_models()
    from core.database import Session as DbSession
    from sqlalchemy import or_

    image_ids, filenames = session_image_refs(db, session_id)
    clauses = [GalleryImage.session_id == session_id]
    if image_ids:
        clauses.append(GalleryImage.id.in_(list(image_ids)))
    if filenames:
        clauses.append(GalleryImage.filename.in_(list(filenames)))
    query = db.query(GalleryImage).filter(
        or_(*clauses),
        # A reference to an image belonging to another chat is not ownership.
        or_(GalleryImage.session_id == session_id, GalleryImage.session_id.is_(None)),
    )
    owner_row = db.query(DbSession.owner).filter(DbSession.id == session_id).first()
    if owner_row is not None:
        query = query.filter(or_(GalleryImage.owner == owner_row[0], GalleryImage.owner.is_(None)))
    images = query.all()
    if not images:
        return []
    kept = _shown_by_another_chat(db, session_id, images)
    return [img for img in images if img.id not in kept]


def cleanup_session_images(session_id: str, db=None) -> int:
    """Soft-delete Gallery rows and unlink generated files owned by a chat."""
    _, _, SessionLocal = _database_models()
    owns_db = db is None
    db = db or SessionLocal()
    try:
        images = session_gallery_images(db, session_id)
        removed = 0
        for img in images:
            img.is_active = False
            if img.filename:
                path = _generated_image_path_for_cleanup(img.filename)
                if path and path.exists():
                    try:
                        path.unlink()
                    except Exception as exc:
                        logger.warning(
                            "Could not remove generated image %s for deleted session %s: %s",
                            img.filename,
                            session_id,
                            exc,
                        )
            removed += 1

        if owns_db and images:
            db.commit()
        return removed
    except Exception as exc:
        if owns_db:
            db.rollback()
        logger.warning("Failed to clean images for deleted session %s: %s", session_id, exc)
        return 0
    finally:
        if owns_db:
            db.close()


def wipe_every_session(db, session_manager=None) -> dict:
    """Delete every chat on the install, with the images that belong to them.

    `B1453`. Two admin doors did this and disagreed: `DELETE /api/sessions/all`
    also retired each chat's gallery images and their files, and the Danger
    Zone's *Delete all chats* (`DELETE /api/admin/wipe/chats`) dropped only the
    rows — leaving images whose chat was gone. One function now, the thorough
    one, behind the one door. Commits; the caller owns `db`."""
    from core.database import ChatDataKey, ChatMessage, GalleryImage, Session as DbSession
    from sqlalchemy import or_

    session_ids = [row[0] for row in db.query(DbSession.id).all()]
    count = len(session_ids)
    # `B2414`. Labeled chats are audited before they go, one row per label
    # set (how many, never what), and their keys are shredded with them.
    labeled: dict[str, int] = {}
    for (label_set,) in db.query(DbSession.label_set).filter(DbSession.label_set.isnot(None)).all():
        labeled[label_set] = labeled.get(label_set, 0) + 1
    if labeled:
        from src.events import record_label_audit
        from src.label_policy import parse_set
        for label_set, n in sorted(labeled.items()):
            record_label_audit("admin_wipe", labels=parse_set(label_set), actor="admin",
                               detail={"chats": n})
    image_ids: set[str] = set()
    filenames: set[str] = set()
    for sid in session_ids:
        ids, names = session_image_refs(db, sid)
        image_ids.update(ids)
        filenames.update(names)
    clauses = []
    if session_ids:
        clauses.append(GalleryImage.session_id.in_(session_ids))
    if image_ids:
        clauses.append(GalleryImage.id.in_(list(image_ids)))
    if filenames:
        clauses.append(GalleryImage.filename.in_(list(filenames)))
    images = db.query(GalleryImage).filter(or_(*clauses)).all() if clauses else []
    removed_images = 0
    for img in images:
        img.is_active = False
        if img.filename:
            path = _generated_image_path_for_cleanup(img.filename)
            if path and path.exists():
                try:
                    path.unlink()
                except Exception as exc:
                    logger.warning("Could not remove generated image %s while deleting every chat: %s",
                                   img.filename, exc)
        removed_images += 1
    db.query(ChatMessage).delete()
    db.query(DbSession).delete()
    # A label-private memory's key is not a chat's: those lines outlive the
    # chats they came from (`B2428`).
    db.query(ChatDataKey).filter(~ChatDataKey.session_id.startswith("mem|")).delete(
        synchronize_session=False)
    db.commit()
    if session_manager is not None:
        try:
            session_manager.sessions.clear()
        except Exception:
            pass   # the rows are gone; a stale cache entry 404s on its next read
    logger.info("Deleted every chat (%d) and %d linked images", count, removed_images)
    return {"count": count, "images_deleted": removed_images}
