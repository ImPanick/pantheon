# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2411`. The labels on a chat: set when the chat is made, read wherever a
chat's title is shown.

`session_labels` is the source of truth; `sessions.label_set` is its cache, a
canonical key written in the same transaction (`financial+health`). A
labeled chat is ``sealed``: its messages are stored as ciphertext
(`src/label_crypto.py`) and its turns run `KEPT_APART`
(`src/nobody_mode.session_policy`).

In this phase labels are set when a chat is made ("New labeled chat").
Raising a label on an existing chat, and the confirmed lowering only a person
can do, come with `labels-3`.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from src.label_policy import (
    LabelRefused, canonical_set, effective_policy, parse_set, rows_for, usable_labels,
)


def apply_at_creation(db, session_row, keys: Iterable[str], *, set_by: str = "user") -> Optional[str]:
    """Put *keys* on a chat being made, in the caller's transaction: the
    label rows, the cache column, the sealed flag and the chat's data key.
    Returns the label set, or None for no labels. Raises `LabelRefused` for a
    label that does not exist, is off, or cannot be on (its key missing)."""
    from core.database import SessionLabel, utcnow_naive
    from src.label_crypto import create_chat_key
    keys = [k for k in keys if k]
    if not keys:
        return None
    rows = usable_labels(db, keys)
    label_set = canonical_set(r.key for r in rows)
    for r in rows:
        db.add(SessionLabel(session_id=session_row.id, label=r.key, set_by=set_by,
                            set_at=utcnow_naive()))
    session_row.label_set = label_set
    session_row.sealed = True
    db.flush()
    create_chat_key(db, session_row.id, session_row.owner, rows)
    return label_set


def describe(db, label_set: Optional[str]) -> Optional[Dict]:
    """What a title, the banner and the label menu show for a label set:
    each label's name and colour, and the combined policy in a few words."""
    if not label_set:
        return None
    rows = rows_for(db, parse_set(label_set))
    pol = effective_policy(rows)
    by_key = {r.key: r for r in rows}
    labels = []
    for key in parse_set(label_set):
        r = by_key.get(key)
        labels.append({"key": key, "name": r.name if r else key.replace("_", " ").title(),
                       "color_token": r.color_token if r else None,
                       "level": r.level if r else 0})
    labels.sort(key=lambda d: (-int(d["level"] or 0), d["name"]))
    return {"label_set": label_set, "labels": labels, "summary": pol.summary(),
            "color_token": pol.color_token, "export_allowed": pol.export_allowed,
            "cloud_policy": pol.cloud_policy}


def describe_many(db, label_sets: Iterable[Optional[str]]) -> Dict[str, Dict]:
    """`describe` once per distinct label set."""
    out: Dict[str, Dict] = {}
    for ls in {x for x in label_sets if x}:
        out[ls] = describe(db, ls)
    return out


def labels_of(db, session_id: str) -> List[str]:
    from core.database import SessionLabel
    return sorted(r.label for r in db.query(SessionLabel)
                  .filter(SessionLabel.session_id == session_id).all())


def audit_labels(label_set: Optional[str]) -> List[str]:
    return parse_set(label_set)


def _names_sentence(names) -> str:
    names = [n for n in names if n]
    if len(names) <= 1:
        return "".join(names)
    return ", ".join(names[:-1]) + " and " + names[-1]


def route_guard(db, session_id: Optional[str], owner: Optional[str]):
    """`B2416`–`B2418`. The route guard a labeled chat's turn runs under
    (`src/route_locality.py`), or None for an unlabeled chat. Its labels'
    combined model locality decides how far a call may reach:

    * ``local_only``: local models only, every call;
    * ``baa_only``: local models and cloud endpoints an admin marked *BAA on
      file*;
    * ``allow``: any model, but a cloud provider only after the chat's owner
      has read the notice naming it for this chat.

    A label the catalog no longer has counts as local only, so a chat never
    loosens because an admin deleted its label. Reads the database: call it
    off the event loop."""
    from core.database import Session as DbSession
    from src.label_policy import policy_for_set
    from src.route_locality import RouteGuard
    if not session_id:
        return None
    row = db.query(DbSession.label_set, DbSession.owner).filter(DbSession.id == session_id).first()
    label_set = row[0] if row else None
    if not label_set:
        return None
    pol = policy_for_set(db, label_set)
    cloud = pol.cloud_policy if len(pol.labels) == len(parse_set(label_set)) else "local_only"
    names = _names_sentence(pol.names) or _names_sentence(
        [k.replace("_", " ").title() for k in parse_set(label_set)])
    who = owner or (row[1] if row else None)
    if cloud == "local_only":
        return RouteGuard(local_only=True, session_id=session_id, owner=who, label_set=label_set,
                          sentence=(f"This chat is labeled {names}, so it keeps to local models "
                                    "and nothing in it leaves this server. Switch to a local "
                                    "model to go on."))
    if cloud == "baa_only":
        return RouteGuard(local_only=False, cloud="baa_only", session_id=session_id, owner=who,
                          label_set=label_set,
                          sentence=(f"This chat is labeled {names}, so it keeps to local models "
                                    "and to cloud endpoints with a BAA on file."))
    return RouteGuard(local_only=False, cloud="notice", session_id=session_id, owner=who,
                      label_set=label_set,
                      sentence=f"This chat is labeled {names}.")


__all__ = ["LabelRefused", "apply_at_creation", "describe", "describe_many",
           "labels_of", "audit_labels", "route_guard"]
