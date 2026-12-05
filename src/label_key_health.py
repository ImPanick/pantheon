# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2425`. The key health check for strict labels.

A strict label's key lives outside the data folder (`kek_ref`). If that key
goes missing, or the key now in place is not the one the label's data was
sealed with, the label is **locked**, never deleted: its chats still list,
but sends and reads are refused with the reason, and retention purges wait
(`src/label_retention.py`). Everything resumes once the right key is back.

The check runs at startup and every hour (`app.py`), and on demand from the
admin panel. Each change of state is one `label_audit` row, ``key_missing``
or ``key_restored``, and a warning in the log; the admin panel shows every
locked label at the top of Sensitivity labels.
"""
from __future__ import annotations

import logging
from typing import Dict, List, Optional, Set

logger = logging.getLogger(__name__)

#: How often the running server checks.
CHECK_EVERY_SECONDS = 3600


def _expected_fingerprint(db, row) -> Optional[str]:
    """The fingerprint *row*'s key must have: the one its recovery copy
    confirmed, else the one its stored label keys were wrapped with."""
    if row.kek_fingerprint:
        return row.kek_fingerprint
    from core.database import LabelKey
    for (kek_id,) in (db.query(LabelKey.kek_id)
                      .filter(LabelKey.label == row.key, LabelKey.kek_id.like("strict:%"))
                      .distinct().all()):
        return kek_id[len("strict:"):]
    return None


def _in_use(db, row) -> bool:
    """Whether *row* is on or has keys sealed under it. A strict label that
    is off and never sealed anything (Trade Secret before its key is set) has
    nothing to lock."""
    if row.enabled:
        return True
    from core.database import LabelKey
    return db.query(LabelKey.label).filter(LabelKey.label == row.key).first() is not None


def key_problem(db, row) -> Optional[str]:
    """Why *row*'s key cannot open its data now, or None. Simple keys are
    derived from the app key and always present."""
    if row.key_mode != "strict" or not _in_use(db, row):
        return None
    from src.label_crypto import strict_kek_status
    status = strict_kek_status(row.kek_ref)
    if not status["present"]:
        return "missing"
    want = _expected_fingerprint(db, row)
    if want and want != status["fingerprint"]:
        return "fingerprint"
    return None


def check(db=None) -> Dict[str, List[str]]:
    """Lock every strict label whose key is missing or changed, unlock every
    label whose key is back. Returns the labels newly ``locked`` and
    ``restored``, and every label ``still_locked``. Never raises."""
    from core.database import SessionLocal, utcnow_naive
    from src.events import record_label_audit
    from src.label_crypto import forget_cached_keys
    from src.label_policy import catalog
    out: Dict[str, List[str]] = {"locked": [], "restored": [], "still_locked": []}
    owns = db is None
    db = db or SessionLocal()
    try:
        for row in catalog(db):
            why = key_problem(db, row)
            if why and row.key_locked_at is None:
                row.key_locked_at = utcnow_naive()
                out["locked"].append(row.key)
                logger.warning("label %s locked: its strict key is %s", row.key,
                               "missing" if why == "missing" else "not the one its data was sealed with")
                record_label_audit("key_missing", labels=[row.key], actor="system",
                                   detail={"why": why})
            elif not why and row.key_locked_at is not None:
                row.key_locked_at = None
                out["restored"].append(row.key)
                logger.warning("label %s unlocked: its key is back", row.key)
                record_label_audit("key_restored", labels=[row.key], actor="system")
            if row.key_locked_at is not None:
                out["still_locked"].append(row.key)
        db.commit()
        if out["locked"] or out["restored"]:
            forget_cached_keys()
    except Exception as e:  # noqa: BLE001 — a failed check changes nothing
        logger.warning("label key health check did not run: %s", type(e).__name__)
        try:
            db.rollback()
        except Exception:  # the check already failed and said so; nothing was written
            pass
    finally:
        if owns:
            db.close()
    return out


def locked_labels(db) -> Set[str]:
    """The labels the last check locked."""
    from core.database import SensitivityLabel
    return {k for (k,) in db.query(SensitivityLabel.key)
            .filter(SensitivityLabel.key_locked_at.isnot(None)).all()}


def locked_sentence(db, label_set: Optional[str]) -> Optional[str]:
    """What a person reads when their chat's label is locked, or None."""
    from src.label_policy import parse_set, rows_for
    if not label_set:
        return None
    rows = [r for r in rows_for(db, parse_set(label_set)) if r.key_locked_at is not None]
    if not rows:
        return None
    names = " and ".join(sorted(r.name for r in rows))
    return (f"This chat is locked: the key for its {names} label is not available on this "
            "server right now. Nothing in it is lost, and it opens again once an admin puts "
            "the key back.")


__all__ = ["CHECK_EVERY_SECONDS", "check", "key_problem", "locked_labels", "locked_sentence"]
