# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2557` · A deep research report shared to read, finished or running.

Team collaboration plan, phase 6. A report was a JSON file on disk with an
owner field, and every route answered *not found* to anyone else. Now its
owner shares it with a person or with a group they are in, to read: the
finished report, or a run still going, to watch as it works. Nothing else
of it is anyone else's: hiding a picture, archiving, deleting, cancelling a
run and starting a chat from it stay with its owner.

A share is a grant (`src/access.py`, kind `research`, the run's id as its
`ref`, always the viewer role), so the access review, the audit, an export
and an erase cover it as they cover every other share. A report someone
cannot read is *not found* (control C32). Deleting the report ends every
share of it.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src import access as grants
from src.owner_ids import account_id_of

KIND = "research"
ROLE = "viewer"
SHARES_MAX = 50


class ResearchRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def may_read(db, user: Optional[str], session_id: str, owner: Optional[str]) -> bool:
    """Whether `user` may read this run: it is theirs, or shared with them."""
    if not user or not owner:
        return False
    if user == owner:
        return True
    return grants.resolve(db, account_id_of(user), KIND, session_id, owner_id=account_id_of(owner)) is not None


def _own(user: Optional[str], owner: Optional[str]) -> None:
    if not user or not owner or user != owner:
        raise ResearchRefused("Research not found", 404)


def share(db, user: Optional[str], session_id: str, owner: Optional[str], label: str,
          body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Share the run to read with a person or one of the owner's groups.
    Adds the row; the caller commits."""
    _own(user, owner)
    try:
        kind, principal = grants.principal_of(user, body)
        grants.give(db, kind=KIND, ref=session_id, owner_id=account_id_of(owner), principal_kind=kind,
                    principal_id=principal, role=ROLE, by=user, label=(label or "Research")[:120],
                    cap=SHARES_MAX)
    except grants.GrantRefused as e:
        raise ResearchRefused(e.sentence, e.status)
    db.flush()
    return shares(db, user, session_id, owner)


def shares(db, user: Optional[str], session_id: str, owner: Optional[str]) -> List[Dict[str, Any]]:
    _own(user, owner)
    return grants.shares_on(db, KIND, session_id, owner_id=account_id_of(owner))


def unshare(db, user: Optional[str], session_id: str, owner: Optional[str], share_id: str) -> None:
    _own(user, owner)
    row = grants.live_grant(db, share_id)
    if row is None or row.kind != KIND or row.ref != session_id or row.owner_id != account_id_of(owner):
        raise ResearchRefused("There is no such share of this report.", 404)
    grants.take_back(db, row, by=user)


def gone(db, session_id: str, owner: Optional[str], by: Optional[str]) -> int:
    """The report was deleted: every share of it ends. The caller commits."""
    return grants.take_back_all(db, KIND, session_id, owner_id=account_id_of(owner), by=by)


def shared_with(db, user: Optional[str]) -> List[Dict[str, Any]]:
    """The runs shared with the caller, each once: `{id, owner, since}`. The
    routes read each one's question and state from where the run is kept."""
    me = account_id_of(user) if user else None
    if not me:
        return []
    out: Dict[str, Dict[str, Any]] = {}
    for g in grants.reaching(db, me, (KIND,)):
        if g.ref not in out and g.owner_id != me:
            out[g.ref] = {"id": g.ref, "owner": grants.name_of(g.owner_id), "label": g.label,
                          "since": (g.created_at.isoformat() + "Z") if g.created_at else None}
    return [v for v in out.values() if v["owner"]]
