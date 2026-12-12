# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2557` · A workflow published to a group, for its members to use a copy.

Team collaboration plan, phase 6. A workflow travelled between people only as
a file (`src/workflow_share.py`, `P22-24`): exported by one, imported by
another. Publishing does the same thing without the file. The owner publishes
a workflow to a group they are in; each member finds it under *Published to
your groups* and takes a copy, which is theirs: made from the workflow as it
is saved at that moment, by the file's own rules (no webhook token, no key,
no header's value, no endpoint, every step marked to check and the copy
switched off), and run under its new owner's privileges, never the
publisher's. Nobody runs or edits the published workflow but its owner.

A publication is a grant (`src/access.py`, kind `workflow`, the viewer role,
always to a group), so the access review, the audit, an export and an erase
cover it. A workflow deleted is published nowhere. A group's library, where a
manager approves what goes in, is `src/group_library.py` (`B2568`).
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src import access as grants
from src.owner_ids import account_id_of
from src.workflow_store import WorkflowRefused

KIND = "workflow"
ROLE = "viewer"
GROUPS_MAX = 20


def _owner_id(wf) -> Optional[str]:
    return getattr(wf, "owner_id", None) or account_id_of(wf.owner)


def publish(db, user: str, wf, group_id: Any) -> List[Dict[str, Any]]:
    """Publish the caller's own workflow (`wf`, already looked up as theirs)
    to a group they are in. Checked to export first: a workflow whose file
    would carry a secret is refused here, not when a member copies it. Adds
    the row; the caller commits."""
    from src import workflow_share
    from src.workflow_store import trigger_of
    workflow_share.export_file(db, wf, trigger_of(db, wf))
    try:
        kind, principal = grants.principal_of(user, {"group": group_id})
        grants.give(db, kind=KIND, ref=wf.id, owner_id=_owner_id(wf), principal_kind=kind, principal_id=principal,
                    role=ROLE, by=user, label=(wf.name or "Untitled workflow")[:120], cap=GROUPS_MAX)
    except grants.GrantRefused as e:
        raise WorkflowRefused(e.status, e.sentence)
    db.flush()
    return published_to(db, wf)


def published_to(db, wf) -> List[Dict[str, Any]]:
    """The groups the workflow is published to."""
    return grants.shares_on(db, KIND, wf.id, owner_id=_owner_id(wf))


def unpublish(db, user: str, wf, share_id: str) -> None:
    row = grants.live_grant(db, share_id)
    if row is None or row.kind != KIND or row.ref != wf.id or row.owner_id != _owner_id(wf):
        raise WorkflowRefused(404, "This workflow isn't published there.")
    grants.take_back(db, row, by=user)


def gone(db, wf, by: Optional[str]) -> int:
    """The workflow was deleted: it is published nowhere. The caller commits."""
    return grants.take_back_all(db, KIND, wf.id, owner_id=_owner_id(wf), by=by)


def _published(db, user: Optional[str], share_id: Any):
    """The live publication reaching the caller, and its workflow; else 404."""
    from core.database import Workflow
    me = account_id_of(user) if user else None
    row = grants.grant_reaching(db, share_id, me, (KIND,))
    wf = db.query(Workflow).filter(Workflow.id == row.ref).first() if row is not None else None
    if wf is None or _owner_id(wf) != row.owner_id or row.owner_id == me:
        raise WorkflowRefused(404, "That workflow isn't published to a group you're in.")
    return row, wf


def published_for(db, user: Optional[str]) -> List[Dict[str, Any]]:
    """*Published to your groups*: each workflow once, with who published it,
    to which group, and when it was last saved."""
    from core.database import Group, Workflow
    me = account_id_of(user) if user else None
    if not me:
        return []
    rows = [g for g in grants.reaching(db, me, (KIND,)) if g.owner_id != me]
    if not rows:
        return []
    flows = {w.id: w for w in db.query(Workflow).filter(Workflow.id.in_([g.ref for g in rows])).all()}
    names = {g.id: g.name for g in db.query(Group).filter(Group.id.in_([r.principal_id for r in rows])).all()}
    out: Dict[str, Dict[str, Any]] = {}
    for g in rows:
        wf = flows.get(g.ref)
        if wf is None or _owner_id(wf) != g.owner_id or wf.id in out:
            continue
        out[wf.id] = {"id": g.id, "workflow_id": wf.id, "name": wf.name or "Untitled workflow",
                      "owner": grants.name_of(g.owner_id), "group": names.get(g.principal_id) or "A group",
                      "updated_at": (wf.updated_at.isoformat() + "Z") if getattr(wf, "updated_at", None) else None}
    return sorted(out.values(), key=lambda r: r["updated_at"] or "", reverse=True)


def take_copy(db, user: str, share_id: Any, *, tz: Optional[str] = None):
    """A copy of a workflow published to the caller's group, made theirs by
    the workflow file's rules (`workflow_share.import_file`): switched off,
    every step to check, nothing secret carried over."""
    from src import workflow_share
    from src.workflow_store import trigger_of
    _row, wf = _published(db, user, share_id)
    data = workflow_share.export_file(db, wf, trigger_of(db, wf))
    return workflow_share.import_file(db, user, data, tz=tz)
