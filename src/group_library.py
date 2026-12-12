# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2568` · A group's library: agents, skills and workflows a member offers
the group, and a manager approves.

Team collaboration plan, phase 9, part 2 (the owner, 2026-12-11: *"This is
good. Let's pass back and execute."*). The plan: "A group library: a member
proposes, a group manager approves (same pattern as today's admin approval of
LLM-drafted agents). Hires stay per person and run under the hirer's
privileges." It names a group layer in `src/agents/catalogue.py`, and
publish-to-group for skills and workflows.

* **Offering.** A member offers the group one of their own agents, skills or
  workflows. What is kept is the text it was offered as, at that moment: the
  agent's `AGENT.md`, the skill's `SKILL.md`, or the workflow's file, made by
  the workflow file's own rules (`src/workflow_share.py`), so no key, token or
  header's value goes with it. A later change to the member's own copy changes
  nothing in the library until they offer it again.
* **Checked like the platform's.** An agent offered to a group is checked as
  an agent drafted for the whole server is (`src.apollo.gaps.check_platform`):
  the lint, and only Pantheon's own tools, never one an MCP server brings. A
  shipped agent's id is refused, since the library never replaces one. A skill
  goes as its `SKILL.md` alone; files beside it stay the member's.
* **Approving.** The group's owners and managers see what waits, with its
  text, and approve or decline it, with a note the member hears. What an owner
  or manager offers is approved as it is offered, since they are the ones who
  approve. A newer offer of the same thing, once approved, replaces the older.
  Each step is a row of the sharing audit.
* **Using it.** An approved agent is in the Agents hall of everyone in the
  group (the catalogue's group layer); each person hires it for themselves,
  and it runs as their hire, under their own privileges, as every hire does.
  An approved skill or workflow is taken as a copy of one's own: a skill by
  the skills import, a workflow by the workflow file's import (switched off,
  every step to check). Leaving the group takes its agents out of one's hall;
  copies already taken are one's own.
* **Removing.** The member who offered something withdraws it while it
  waits; an owner or manager takes anything out. An erased account's waiting
  offers are withdrawn; what was approved stays for the group, offered by
  "Former member".
"""

from __future__ import annotations

import json
import os
import shutil
from typing import Any, Dict, List, Optional, Tuple

from src.groups import GroupRefused

KINDS = ("agent", "skill", "workflow")
KIND_WORDS = {"agent": "Agent", "skill": "Skill", "workflow": "Workflow"}
STATES = ("waiting", "approved", "declined", "withdrawn")
MANAGERS = ("owner", "manager")
NOTE_MAX = 600
TEXT_MAX = 200_000
LIST_MAX = 300
REPLACED = "Replaced by a newer version."

NO_SUCH = "That isn't in this group's library."
AGENT_IS_HIRED = ("An agent from the library is hired from Agents, where it is listed for everyone "
                  "in the group. Each hire is the hirer's own.")


def _db():
    from core.database import SessionLocal
    return SessionLocal()


def _now():
    from core.database import utcnow_naive
    return utcnow_naive()


def _iso(when) -> Optional[str]:
    return when.isoformat() + "Z" if when else None


def _name(account_id: Optional[str]) -> str:
    from src import access
    return (access.name_of(account_id) if account_id else None) or "Former member"


def _skills():
    from services.memory.skills import SkillsManager
    from src.constants import DATA_DIR
    return SkillsManager(DATA_DIR)


def group_root(group_id: str, data_dir: Optional[str] = None) -> str:
    """Where a group's approved agents live, for the catalogue's group layer."""
    from src.constants import DATA_DIR
    return os.path.join(data_dir or DATA_DIR, "agent_groups", str(group_id))


def groups_of(owner: Optional[str]) -> List[str]:
    """The ids of the open groups this person is in now, oldest group first:
    the catalogue reads their libraries in this order, the first one winning
    an id two of them share. Nothing at all when the database can't say."""
    from src.owner_ids import account_id_of
    me = account_id_of(owner) if owner else None
    if not me:
        return []
    try:
        from core.database import Group, GroupMember
        db = _db()
        try:
            rows = (db.query(Group.id).join(GroupMember, GroupMember.group_id == Group.id)
                    .filter(GroupMember.account_id == me, GroupMember.left_at.is_(None),
                            Group.archived_at.is_(None))
                    .order_by(Group.created_at.asc(), Group.id.asc()).all())
            return [r[0] for r in rows]
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — no database, no group layer: the hall still opens
        return []


def _place(db, auth, user: str, group_id: Any, as_admin: bool) -> Tuple[Any, Any, bool]:
    """The group, the asker's membership, and whether they may approve."""
    from src import groups
    group, mine, is_admin = groups._group_for(db, auth, user, str(group_id or ""), as_admin)
    may_manage = bool(is_admin or (mine is not None and mine.role in MANAGERS))
    return group, mine, may_manage


def _item(db, group, item_id: Any):
    from core.database import GroupLibraryItem
    row = (db.query(GroupLibraryItem)
           .filter(GroupLibraryItem.id == str(item_id or ""), GroupLibraryItem.group_id == group.id)
           .first())
    if row is None:
        raise GroupRefused(404, NO_SUCH)
    return row


def _audit(action: str, user: str, me: Optional[str], group, row) -> Dict[str, Any]:
    """One sharing-audit row, to write once the change is committed: the audit
    writes in a session of its own, which SQLite would hold back behind ours."""
    return {"action": action, "actor": user, "actor_id": me, "subject_id": row.proposed_by,
            "group_id": group.id, "group": group.name,
            "detail": {"kind": row.kind, "ref": row.ref, "item": row.id}}


def _write_audit(rows: List[Dict[str, Any]]) -> None:
    from src.events import record_access_audit
    for row in rows:
        action = row.pop("action")
        record_access_audit(action, **row)


def _tell(db, recipients: List[str], me: Optional[str], title: str, body: str, row) -> None:
    from src import notifications
    to = [r for r in dict.fromkeys(recipients) if r and r != me]
    if to:
        notifications.queue(db, to, kind="library", actor_id=me, title=title[:200], body=body[:600],
                            link="", subject=f"library:{row.id}")


def _managers(db, group_id: str) -> List[str]:
    from core.database import GroupMember
    return [m.account_id for m in db.query(GroupMember)
            .filter(GroupMember.group_id == group_id, GroupMember.left_at.is_(None),
                    GroupMember.role.in_(MANAGERS)).all()]


# ── what a person can offer ─────────────────────────────────────────────────

def offerable(user: str, *, data_dir: Optional[str] = None, skills: Any = None) -> Dict[str, Any]:
    """The person's own agents, skills and workflows, to choose one to offer."""
    from core.database import Workflow
    from src.agents import catalogue as C
    from src.owner_ids import owned
    own, _broken = C._layer(C.own_root(user, data_dir), "own")
    agents = sorted(({"ref": m.id, "name": m.name} for m in own.values()), key=lambda a: a["name"].lower())
    sm = skills or _skills()
    names = sorted({str(s.get("name")) for s in (sm.load(owner=user) or []) if s.get("name")}, key=str.lower)
    db = _db()
    try:
        flows = db.query(Workflow).filter(owned(Workflow, user)).all()
        workflows = sorted(({"ref": w.id, "name": w.name or "Untitled workflow"} for w in flows),
                           key=lambda w: w["name"].lower())
    finally:
        db.close()
    return {"agent": agents, "skill": [{"ref": n, "name": n} for n in names], "workflow": workflows}


def _snapshot(db, user: str, kind: str, ref: str, *, data_dir: Optional[str], skills: Any):
    """`(ref, name, text)` of the person's own thing, as it is now."""
    if kind == "agent":
        from src.agents.catalogue import MANIFEST_NAME, SHIPPED_ROOT, own_root
        from src.agents.manifest import ManifestRefused
        from src.apollo.gaps import check_platform
        if not ref or "/" in ref or "\\" in ref or ref.startswith("."):
            raise GroupRefused(404, "You have no agent by that id.")
        path = os.path.join(own_root(user, data_dir), ref, MANIFEST_NAME)
        try:
            with open(path, "r", encoding="utf-8") as fh:
                text = fh.read()
        except (OSError, UnicodeDecodeError):
            raise GroupRefused(404, "You have no agent by that id.") from None
        try:
            m = check_platform(text)
        except ManifestRefused as refused:
            raise GroupRefused(400, f"It doesn't pass its check: {refused.sentence}") from None
        if m.id != ref:
            raise GroupRefused(400, f"The folder is “{ref}” but the file's id is “{m.id}”; they have to match.")
        if os.path.isfile(os.path.join(SHIPPED_ROOT, m.id, MANIFEST_NAME)):
            raise GroupRefused(409, f"{m.id} is a shipped agent's id, and a library never replaces one. "
                                    f"Give your agent its own id first.")
        return m.id, m.name, text
    if kind == "skill":
        files = (skills or _skills()).export_skill(ref, owner=user) if ref else None
        text = (files or {}).get("SKILL.md")
        if not text:
            raise GroupRefused(404, "You have no skill by that name.")
        return ref, ref, text
    if kind == "workflow":
        from src import workflow_share
        from src.workflow_store import WorkflowRefused, owned_workflow, trigger_of
        try:
            wf = owned_workflow(db, ref, user)
            data = workflow_share.export_file(db, wf, trigger_of(db, wf))
        except WorkflowRefused as refused:
            raise GroupRefused(refused.status, refused.sentence) from None
        return wf.id, wf.name or "Untitled workflow", json.dumps(data)
    raise GroupRefused(400, "Offer an agent, a skill or a workflow.")


# ── the library's agents on disk ────────────────────────────────────────────

def _forget(path: str) -> None:
    from src.agents import catalogue as C
    with C._lock:
        C._cache.pop(path, None)


def _place_agent(row, data_dir: Optional[str]) -> None:
    from src.agents.catalogue import MANIFEST_NAME
    folder = os.path.join(group_root(row.group_id, data_dir), row.ref)
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, MANIFEST_NAME)
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(row.text)
    os.replace(tmp, path)
    _forget(path)


def _drop_agent(row, data_dir: Optional[str]) -> None:
    from src.agents.catalogue import MANIFEST_NAME
    folder = os.path.join(group_root(row.group_id, data_dir), row.ref)
    _forget(os.path.join(folder, MANIFEST_NAME))
    shutil.rmtree(folder, ignore_errors=True)


def _approve(db, row, me: Optional[str], data_dir: Optional[str]) -> None:
    """Approve `row`; a previously approved version of the same thing goes."""
    from core.database import GroupLibraryItem
    for old in (db.query(GroupLibraryItem)
                .filter(GroupLibraryItem.group_id == row.group_id, GroupLibraryItem.kind == row.kind,
                        GroupLibraryItem.ref == row.ref, GroupLibraryItem.state == "approved",
                        GroupLibraryItem.id != row.id).all()):
        old.state, old.note = "withdrawn", REPLACED
    row.state, row.decided_by, row.decided_at = "approved", me, _now()
    if row.kind == "agent":
        _place_agent(row, data_dir)


# ── the library itself ──────────────────────────────────────────────────────

def _row(row, me: Optional[str], may_manage: bool) -> Dict[str, Any]:
    out = {"id": row.id, "kind": row.kind, "kind_word": KIND_WORDS.get(row.kind, row.kind), "ref": row.ref,
           "name": row.name, "state": row.state, "offered_by": _name(row.proposed_by),
           "offered_at": _iso(row.proposed_at), "decided_by": _name(row.decided_by) if row.decided_by else None,
           "decided_at": _iso(row.decided_at), "note": row.note, "mine": bool(me) and row.proposed_by == me,
           "may_decide": may_manage and row.state == "waiting",
           "may_remove": row.state in ("waiting", "approved") and (
               may_manage or (row.state == "waiting" and bool(me) and row.proposed_by == me)),
           "may_take": row.state == "approved" and row.kind in ("skill", "workflow")}
    if row.kind == "agent":
        out["asks"] = _asks(row.text)
    if may_manage and row.state == "waiting":
        out["text"] = row.text            # what an approver reads before approving
    return out


def _asks(text: str) -> List[str]:
    """The tools an offered agent names, for whoever decides on it."""
    try:
        from src.agents.manifest import parse_manifest
        return list(parse_manifest(text, source="group").tools)
    except Exception:  # noqa: BLE001 — a row that no longer parses names nothing
        return []


def listing(auth, user: str, group_id: Any, *, as_admin: bool = False) -> Dict[str, Any]:
    """The library as the asker sees it: what is approved; what waits, to
    those who approve and to the member who offered it; and their own
    declined offers with the note."""
    from core.database import GroupLibraryItem
    db = _db()
    try:
        group, mine, may_manage = _place(db, auth, user, group_id, as_admin)
        me = auth.account_id(user)
        rows = (db.query(GroupLibraryItem).filter(GroupLibraryItem.group_id == group.id,
                                                  GroupLibraryItem.state != "withdrawn")
                .order_by(GroupLibraryItem.proposed_at.desc()).limit(LIST_MAX).all())
        shown = [r for r in rows if r.state == "approved"
                 or (r.state == "waiting" and (may_manage or r.proposed_by == me))
                 or (r.state == "declined" and r.proposed_by == me)]
        return {"group": {"id": group.id, "name": group.name}, "may_manage": may_manage,
                "may_offer": mine is not None and group.archived_at is None,
                "items": [_row(r, me, may_manage) for r in shown]}
    finally:
        db.close()


def propose(auth, user: str, group_id: Any, kind: Any, ref: Any, *, as_admin: bool = False,
            data_dir: Optional[str] = None, skills: Any = None) -> Dict[str, Any]:
    """A member offers the group one of their own agents, skills or workflows."""
    from core.database import GroupLibraryItem
    kind = str(kind or "")
    if kind not in KINDS:
        raise GroupRefused(400, "Offer an agent, a skill or a workflow.")
    db = _db()
    try:
        group, mine, may_manage = _place(db, auth, user, group_id, as_admin)
        if mine is None:
            raise GroupRefused(403, "Only a member of the group offers it something.")
        if group.archived_at is not None:
            raise GroupRefused(409, "The group is archived, so its library takes nothing new.")
        ref, name, text = _snapshot(db, user, kind, str(ref or "").strip(), data_dir=data_dir, skills=skills)
        if len(text) > TEXT_MAX:
            raise GroupRefused(400, "That is larger than a library entry holds.")
        me = auth.account_id(user)
        waiting = (db.query(GroupLibraryItem)
                   .filter(GroupLibraryItem.group_id == group.id, GroupLibraryItem.kind == kind,
                           GroupLibraryItem.ref == ref, GroupLibraryItem.state == "waiting").first())
        if waiting is not None:
            raise GroupRefused(409, f"{name} is already waiting on the group's managers.")
        row = GroupLibraryItem(group_id=group.id, kind=kind, ref=ref, name=name[:200], text=text,
                               state="waiting", proposed_by=me)
        db.add(row)
        db.flush()
        audit = [_audit("library_proposed", user, me, group, row)]
        manages = mine.role in MANAGERS
        if manages:
            _approve(db, row, me, data_dir)
            audit.append(_audit("library_approved", user, me, group, row))
        else:
            _tell(db, _managers(db, group.id), me,
                  f"{user} offered {group.name} the {kind} {name}",
                  "It waits for an owner or manager of the group to approve it.", row)
        db.commit()
        _write_audit(audit)
        return _row(row, me, may_manage)
    finally:
        db.close()


def decide(auth, user: str, group_id: Any, item_id: Any, approve: bool, note: Any = None, *,
           as_admin: bool = False, data_dir: Optional[str] = None) -> Dict[str, Any]:
    """An owner or manager approves or declines what waits."""
    db = _db()
    try:
        group, _mine, may_manage = _place(db, auth, user, group_id, as_admin)
        if not may_manage:
            raise GroupRefused(403, "Only the group's owners and managers approve its library.")
        row = _item(db, group, item_id)
        if row.state != "waiting":
            raise GroupRefused(409, "That one is already settled.")
        me = auth.account_id(user)
        said = str(note or "").strip()[:NOTE_MAX] or None
        if approve:
            if row.kind == "agent":
                from src.agents.manifest import ManifestRefused
                from src.apollo.gaps import check_platform
                try:
                    check_platform(row.text)       # the tools Pantheon has may have changed since
                except ManifestRefused as refused:
                    raise GroupRefused(409, f"It no longer passes its check: {refused.sentence}") from None
            row.note = said
            _approve(db, row, me, data_dir)
            audit = _audit("library_approved", user, me, group, row)
            where = "in the Agents hall of everyone in the group" if row.kind == "agent" \
                else "in the group's library for everyone in it to take a copy"
            _tell(db, [row.proposed_by], me, f"{user} approved your {row.kind} {row.name} for {group.name}",
                  f"It is {where}." + (f" {said}" if said else ""), row)
        else:
            row.state, row.decided_by, row.decided_at, row.note = "declined", me, _now(), said
            audit = _audit("library_declined", user, me, group, row)
            _tell(db, [row.proposed_by], me, f"{user} declined your {row.kind} {row.name} for {group.name}",
                  said or "No note was given.", row)
        db.commit()
        _write_audit([audit])
        return _row(row, me, may_manage)
    finally:
        db.close()


def remove(auth, user: str, group_id: Any, item_id: Any, *, as_admin: bool = False,
           data_dir: Optional[str] = None) -> Dict[str, Any]:
    """The member who offered it withdraws it while it waits; an owner or
    manager takes anything out. Copies already taken stay their takers'."""
    db = _db()
    try:
        group, _mine, may_manage = _place(db, auth, user, group_id, as_admin)
        row = _item(db, group, item_id)
        me = auth.account_id(user)
        own = bool(me) and row.proposed_by == me and row.state == "waiting"
        if row.state not in ("waiting", "approved") or not (may_manage or own):
            raise GroupRefused(404, NO_SUCH)
        was = row.state
        row.state, row.decided_by, row.decided_at = "withdrawn", me, _now()
        if was == "approved" and row.kind == "agent":
            _drop_agent(row, data_dir)
        audit = _audit("library_removed", user, me, group, row)
        db.commit()
        _write_audit([audit])
        return {"removed": row.id}
    finally:
        db.close()


def _approved_for(db, auth, user: str, group_id: Any, item_id: Any, as_admin: bool):
    group, mine, _may = _place(db, auth, user, group_id, as_admin)
    row = _item(db, group, item_id)
    if mine is None or row.state != "approved" or group.archived_at is not None:
        raise GroupRefused(404, NO_SUCH)
    return group, row


def take(auth, user: str, group_id: Any, item_id: Any, *, tz: Optional[str] = None,
         as_admin: bool = False, skills: Any = None) -> Dict[str, Any]:
    """A copy of an approved skill or workflow, the taker's own from then on."""
    db = _db()
    try:
        _group, row = _approved_for(db, auth, user, group_id, item_id, as_admin)
        if row.kind == "agent":
            raise GroupRefused(409, AGENT_IS_HIRED)
        if row.kind == "skill":
            entry = (skills or _skills()).import_bundle_from_files({"SKILL.md": row.text}, owner=user,
                                                                   category="group", publish=True)
            notes = []
            if entry.get("_renamed_from"):
                notes.append(f"You have a skill named {entry['_renamed_from']} already, so this one was "
                             f"saved as {entry.get('name')}.")
            return {"kind": "skill", "skill": entry.get("name"), "notes": notes}
        from src import workflow_share
        from src.workflow_store import WorkflowRefused
        try:
            made = workflow_share.import_file(db, user, json.loads(row.text), tz=tz)
        except WorkflowRefused as refused:
            raise GroupRefused(refused.status, refused.sentence) from None
        db.commit()
        return {"kind": "workflow", "workflow": {"id": made.wf.id, "name": made.wf.name},
                "notes": list(made.notes or []), "missing": made.missing}
    finally:
        db.close()


# ── an account going away, and its export ──────────────────────────────────

def forget_account(account_id: Optional[str]) -> int:
    """An erased account's waiting offers are withdrawn; what was approved
    stays for the group, offered by "Former member"."""
    from core.database import GroupLibraryItem
    if not account_id:
        return 0
    db = _db()
    try:
        n = (db.query(GroupLibraryItem)
             .filter(GroupLibraryItem.proposed_by == account_id, GroupLibraryItem.state == "waiting")
             .update({GroupLibraryItem.state: "withdrawn"}, synchronize_session=False))
        db.commit()
        return int(n or 0)
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """For a person's own export: everything they offered a group, as they
    offered it, and what became of it."""
    from core.database import Group, GroupLibraryItem
    if not account_id:
        return []
    db = _db()
    try:
        rows = (db.query(GroupLibraryItem).filter(GroupLibraryItem.proposed_by == account_id)
                .order_by(GroupLibraryItem.proposed_at.asc()).all())
        names = {g.id: g.name for g in db.query(Group).filter(Group.id.in_({r.group_id for r in rows})).all()} \
            if rows else {}
        return [{"group": names.get(r.group_id, ""), "kind": r.kind, "name": r.name, "state": r.state,
                 "offered_at": _iso(r.proposed_at), "decided_at": _iso(r.decided_at), "note": r.note,
                 "text": r.text} for r in rows]
    finally:
        db.close()
