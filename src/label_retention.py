# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2423`. Retention for labeled chats: purge after a window, never before a
hold.

Each label set's window and hold come from `effective_policy` (decision 12):
the shortest purge window of its labels and the longest minimum hold. A chat
is purged only when **both** have passed: no activity for the purge window,
and older than the hold. When a set's window is shorter than its hold, the
hold wins (nothing goes early) and the conflict is flagged once in the label
audit and on the admin panel, so the admin can fix one of the two labels.

A purge deletes the chat through `SessionManager.delete_session`, which
destroys the chat's data key first: every sealed copy of the chat, in the
database or in a backup, stops opening (a crypto-shred). Each purge is one
``retention_purge`` audit row per label set (how many, never what).

A set holding a locked label (`src/label_key_health.py`) is paused: nothing
under it is purged until its key is back.

`preview` is the dry run the admin panel shows; `run` does it. The server
runs it nightly (`app.py`).
"""
from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)


def _activity(row) -> Optional[datetime]:
    return row.last_message_at or row.updated_at or row.created_at


def _conflict_already_flagged(label_set: str) -> bool:
    from src.events import label_audit_rows
    from src.label_policy import parse_set
    want = parse_set(label_set)
    return any(r["labels"] == want for r in label_audit_rows(limit=5000, action="retention_conflict"))


def preview(db, *, now: Optional[datetime] = None) -> Dict[str, Any]:
    """What a run would do now, changing nothing: per label set its window,
    hold, whether it is paused or in conflict, and the chats due (ids and how
    many, never titles or text)."""
    from core.database import Session as DbSession, utcnow_naive
    from src.label_key_health import locked_labels
    from src.label_policy import parse_set, policy_for_set
    now = now or utcnow_naive()
    locked = locked_labels(db)
    sets = [ls for (ls,) in db.query(DbSession.label_set)
            .filter(DbSession.label_set.isnot(None)).distinct().all() if ls]
    out: List[Dict[str, Any]] = []
    for label_set in sorted(sets):
        pol = policy_for_set(db, label_set)
        keys = parse_set(label_set)
        entry: Dict[str, Any] = {
            "label_set": label_set, "names": list(pol.names),
            "retention_days": pol.retention_days, "hold_min_days": pol.hold_min_days,
            "conflict": bool(pol.retention_conflict), "paused": None, "due": [],
        }
        stuck = sorted(set(keys) & locked)
        if stuck:
            entry["paused"] = ("A label's key is missing, so purges for this set wait until "
                               "it is back: " + ", ".join(stuck))
        if len(pol.labels) != len(keys):
            # A label the catalog lost: keep everything rather than guess.
            entry["paused"] = entry["paused"] or "A label of this set is no longer in the catalog."
        if pol.retention_days and not entry["paused"]:
            idle_before = now - timedelta(days=int(pol.retention_days))
            born_before = now - timedelta(days=int(pol.hold_min_days or 0))
            for row in (db.query(DbSession.id, DbSession.created_at, DbSession.updated_at,
                                 DbSession.last_message_at)
                        .filter(DbSession.label_set == label_set).all()):
                seen = _activity(row)
                if seen is None or row.created_at is None:
                    continue
                if seen <= idle_before and row.created_at <= born_before:
                    entry["due"].append(row.id)
        entry["due_count"] = len(entry["due"])
        out.append(entry)
    return {"sets": out, "due_total": sum(e["due_count"] for e in out),
            "checked_at": now.isoformat() + "Z"}


def run(session_manager, *, now: Optional[datetime] = None, actor: str = "system") -> Dict[str, Any]:
    """Purge every chat `preview` finds due, audit each set once, flag each
    conflict once. Returns the preview with ``purged`` counts. Never raises."""
    from core.database import SessionLocal
    from src.events import record_label_audit
    from src.label_policy import parse_set
    db = SessionLocal()
    try:
        plan = preview(db, now=now)
    finally:
        db.close()
    total = 0
    for entry in plan["sets"]:
        if entry["conflict"] and not _conflict_already_flagged(entry["label_set"]):
            record_label_audit("retention_conflict", labels=parse_set(entry["label_set"]),
                               actor=actor, detail={"retention_days": entry["retention_days"],
                                                    "hold_min_days": entry["hold_min_days"]})
        purged = 0
        for sid in entry["due"]:
            try:
                if session_manager is not None and session_manager.delete_session(sid):
                    purged += 1
            except Exception as e:  # noqa: BLE001 — the next run tries again
                logger.warning("retention purge of a labeled chat failed: %s", type(e).__name__)
        entry["purged"] = purged
        total += purged
        if purged:
            record_label_audit("retention_purge", labels=parse_set(entry["label_set"]),
                               actor=actor, detail={"chats": purged,
                                                    "retention_days": entry["retention_days"],
                                                    "hold_min_days": entry["hold_min_days"]})
    plan["purged_total"] = total
    return plan


__all__ = ["preview", "run"]
