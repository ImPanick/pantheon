# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2491` — a note's past versions, and putting one back.

Before an edit replaces a note's words (its title, text, checklist or kind),
the state it replaces is kept as a :class:`core.database.NoteVersion`. The
person's own edits are kept at most once every few minutes, because the
editor saves as they type and a tick is a save; the assistant's edits are
kept every time, so each one can be undone; putting a version back keeps the
state it replaces too, so a restore can itself be undone.

Only the words count. A pin, a colour, a reminder, the sort order or an
agent's bookkeeping on an item change a note without making a version.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Mapping, Optional

from src.note_edits import _items

SOURCES = ("user", "agent", "restore")
# The person's edits within this long of their last kept version are one edit.
USER_EDIT_WINDOW = timedelta(minutes=10)
# Versions kept for each note; the oldest go first.
KEEP_PER_NOTE = 50


def note_snapshot(note: Any) -> dict:
    """The words of ``note`` (a row or a mapping) as a plain dict."""
    get = note.get if isinstance(note, Mapping) else (lambda k: getattr(note, k, None))
    return {
        "title": get("title") or "",
        "content": get("content"),
        "items": get("items"),
        "note_type": get("note_type") or "note",
    }


def words_differ(before: Mapping[str, Any], after: Mapping[str, Any]) -> bool:
    """Whether two snapshots differ in what a person reads."""
    if (before.get("title") or "").strip() != (after.get("title") or "").strip():
        return True
    if (before.get("content") or "") != (after.get("content") or ""):
        return True
    if _items(before.get("items")) != _items(after.get("items")):
        return True
    return (before.get("note_type") or "note") != (after.get("note_type") or "note")


def should_keep(source: str, latest_source: Optional[str],
                latest_at: Optional[datetime], now: datetime) -> bool:
    """Whether a change by ``source`` keeps a new version, given the note's
    newest kept version (its source and time, or None for none)."""
    if source != "user" or latest_at is None or latest_source != "user":
        return True
    return now - latest_at >= USER_EDIT_WINDOW


def version_to_dict(v: Any) -> dict:
    return {
        "id": v.id,
        "note_id": v.note_id,
        "title": v.title or "",
        "content": v.content,
        "items": [{"text": t, "done": d} for t, d in _items(v.items)],
        "note_type": v.note_type or "note",
        "source": v.source or "user",
        "created_at": v.created_at.isoformat() + "Z" if v.created_at else None,
    }


def keep_note_version(db, note: Any, before: Mapping[str, Any], source: str,
                      now: Optional[datetime] = None):
    """Keep ``before`` as a version of ``note`` when ``note``'s words now
    differ from it. Adds the row to ``db`` without committing; the caller's
    commit saves it with the edit. Returns the row, or None."""
    from core.database import NoteVersion
    from src.utc_clock import utcnow_naive

    if source not in SOURCES:
        raise ValueError(f"unknown version source: {source!r}")
    if not words_differ(before, note_snapshot(note)):
        return None
    now = now or utcnow_naive()
    latest = (db.query(NoteVersion)
              .filter(NoteVersion.note_id == note.id)
              .order_by(NoteVersion.created_at.desc())
              .first())
    if latest is not None and not should_keep(source, latest.source, latest.created_at, now):
        return None
    row = NoteVersion(
        note_id=note.id, owner=note.owner,
        title=before.get("title") or "", content=before.get("content"),
        items=before.get("items"), note_type=before.get("note_type") or "note",
        source=source, created_at=now,
    )
    db.add(row)
    db.flush()
    old = (db.query(NoteVersion.id)
           .filter(NoteVersion.note_id == note.id)
           .order_by(NoteVersion.created_at.desc())
           .offset(KEEP_PER_NOTE)   # the new row is already counted
           .all())
    if old:
        db.query(NoteVersion).filter(NoteVersion.id.in_([r[0] for r in old])).delete(
            synchronize_session=False)
    return row


def drop_note_versions(db, note_id: str) -> None:
    """Delete a note's versions; called wherever the note itself is deleted."""
    from core.database import NoteVersion
    db.query(NoteVersion).filter(NoteVersion.note_id == note_id).delete(
        synchronize_session=False)
