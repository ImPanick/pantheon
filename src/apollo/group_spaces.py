# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2567` · A space shared with a group, and goals handed to its members.

Team collaboration plan, phase 9, part 1 (the owner, 2026-12-11: *"This is
good. Let's pass back and execute."*). The plan: "Personal Apollo stays
personal. Add group spaces: owned by a group, readable by its members, with
the same read-only grants and airgaps spaces have now. A goal can be filed
into a group space and handed off to a group member."

* **A group space** is one of a person's spaces shared with one group they
  are in: a grant of kind `space` to that group (`src/access.py`), so it is
  in the sharing audit and the access review, and every member hears of it.
  The space keeps its keeper, the person whose space it is: its goals,
  notebook, grants and airgap are theirs as before, and Apollo works in it as
  theirs. Every member of the group reads its goals (what each is, where it
  stands, what it came to, the question it asks) and its open notebook
  lines. A sealed goal is the keeper's alone and is never shown. What Apollo
  was told in the space (its memory lines) stays the keeper's.
* **Airgaps hold.** An airgapped space, or one inside an airgap, shares
  nothing: it can't be made a group space, and airgapping a group space ends
  the share (`src.apollo.spaces.set_airgap`). Deleting the space ends it too.
* **Filing and handing off.** The keeper files a goal into the space as into
  any of their spaces, and hands a goal in it to a member of the group. The
  member then answers its question, starts it, stops it and marks it done,
  from the group space. The goal stays the keeper's: its runs go on under the
  keeper's roster and models, as a board's goal does for its editors
  (`src.boards.goals`, `B2556`), and what it spends on a paid model counts
  against the group's monthly budget, logged to the member it was handed to
  (`src.group_budget`). A member who leaves the group, or loses the share,
  can do none of it; the keeper takes a goal back at any time.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from src import access as grants
from src.apollo.errors import ApolloRefused

KIND = "space"
GOALS_MAX = 200
NOTES_MAX = 100
ACTIONS = ("answer", "start", "stop", "done")

NO_SUCH = "There is no such group space."
SEALED = ("An airgapped space shares nothing, so it can't be a group's. Turn the airgap off "
          "first, if it should be shared.")
NOT_HANDED = "That goal isn't handed to you."


def _me(user: Optional[str]) -> Optional[str]:
    from src.owner_ids import account_id_of
    return account_id_of(user) if user else None


def _owner_id(space) -> Optional[str]:
    from src.owner_ids import account_id_of
    return getattr(space, "owner_id", None) or account_id_of(space.owner)


def _space(db, space_id: Any):
    from core.database import ApolloSpace
    return db.query(ApolloSpace).filter(ApolloSpace.id == str(space_id or "")).first()


def _sealed(db, space) -> bool:
    from src.apollo import spaces as S
    return S.edge_of(S._all(db, space.owner), space.id) is not None


def group_grant(db, space):
    """The live grant that shares this space with a group, or None."""
    if space is None:
        return None
    live = grants.on(db, KIND, space.id, owner_id=_owner_id(space))
    return next((g for g in live if g.principal_kind == "group"), None)


def _group(db, group_id: Optional[str]):
    from core.database import Group
    if not group_id:
        return None
    return db.query(Group).filter(Group.id == group_id, Group.archived_at.is_(None)).first()


def role_of(db, user: Optional[str], space) -> Optional[str]:
    """`owner` for the keeper, `viewer` for a member of the group it is shared
    with, else None. An airgapped space is its keeper's alone."""
    if space is None:
        return None
    me = _me(user)
    if not me:
        return None
    if me == _owner_id(space) or space.owner == user:
        return "owner"
    if group_grant(db, space) is None or _sealed(db, space):
        return None
    return grants.resolve(db, me, KIND, space.id, owner_id=_owner_id(space))


# ── the keeper shares a space with a group ─────────────────────────────────

def shared_with(db, user: str, space_id: Any) -> Dict[str, Any]:
    """For the keeper's own space: the group it is shared with, if any."""
    from src.apollo import spaces as S
    space = S.get(db, user, space_id)
    row = group_grant(db, space)
    group = _group(db, row.principal_id) if row is not None else None
    return {"group": {"id": group.id, "name": group.name} if group is not None else None,
            "sealed": _sealed(db, space)}


def share(db, user: str, space_id: Any, group_id: Any) -> Dict[str, Any]:
    """Share one of the person's own spaces with a group they are in."""
    from src.apollo import spaces as S
    space = S.get(db, user, space_id)
    if _sealed(db, space):
        raise ApolloRefused(SEALED, 409)
    row = group_grant(db, space)
    if row is not None and row.principal_id != str(group_id or ""):
        raise ApolloRefused("This space is shared with a group already. Stop sharing it with "
                            "that group first.", 409)
    try:
        kind, pid = grants.principal_of(user, {"group": group_id})
        if kind != "group":
            raise ApolloRefused("Name a group you are in.")
        grants.give(db, kind=KIND, ref=space.id, owner_id=_owner_id(space), principal_id=pid,
                    principal_kind="group", role="viewer", by=user, label=space.name)
    except grants.GrantRefused as e:
        raise ApolloRefused(e.sentence, e.status)
    return shared_with(db, user, space.id)


def end(db, space, *, by: Optional[str]) -> int:
    """The space stops being a group's: its share goes, and every goal in it
    comes back from whoever it was handed to. Answers how many shares went."""
    from core.database import ApolloTask
    n = grants.take_back_all(db, KIND, space.id, owner_id=_owner_id(space), by=by)
    (db.query(ApolloTask).filter(ApolloTask.owner == space.owner, ApolloTask.space_id == space.id,
                                 ApolloTask.handed_to_id.isnot(None))
     .update({ApolloTask.handed_to_id: None}, synchronize_session=False))
    return n


def unshare(db, user: str, space_id: Any) -> Dict[str, Any]:
    from src.apollo import spaces as S
    space = S.get(db, user, space_id)
    end(db, space, by=user)
    return shared_with(db, user, space.id)


# ── what a member reads ─────────────────────────────────────────────────────

def _name(account_id: Optional[str]) -> Optional[str]:
    return grants.name_of(account_id) if account_id else None


def _goal_row(goal, me: str, keeper: bool) -> Dict[str, Any]:
    handed = goal.handed_to_id
    return {"id": goal.id, "title": goal.title, "state": goal.state,
            "question": goal.question if goal.state == "needs_you" else None,
            "next_step": goal.next_step, "outcome": goal.outcome if goal.state == "done" else None,
            "handed_to": (_name(handed) or "Former member") if handed else None,
            "for_me": bool(handed) and handed == me, "mine": keeper,
            "updated_at": goal.updated_at.isoformat() + "Z" if goal.updated_at else None}


def _members(db, group_id: str, but: Optional[str]) -> List[str]:
    names = [_name(a) for a in grants._members_now(db, group_id) if a and a != but]
    return sorted({n for n in names if n}, key=str.lower)


def view(db, user: str, space_id: Any) -> Dict[str, Any]:
    """The group space as its members see it."""
    from core.database import ApolloNote, ApolloTask
    space = _space(db, space_id)
    role = role_of(db, user, space)
    row = group_grant(db, space) if role else None
    if role is None or row is None:
        raise ApolloRefused(NO_SUCH, 404)
    me = _me(user)
    keeper = role == "owner"
    goals = (db.query(ApolloTask)
             .filter(ApolloTask.owner == space.owner, ApolloTask.space_id == space.id,
                     ApolloTask.parent_id.is_(None), ApolloTask.sealed.isnot(True))
             .order_by(ApolloTask.updated_at.desc()).limit(GOALS_MAX).all())
    notes = (db.query(ApolloNote)
             .filter(ApolloNote.owner == space.owner, ApolloNote.space_id == space.id,
                     ApolloNote.state == "open")
             .order_by(ApolloNote.updated_at.desc()).limit(NOTES_MAX).all())
    group = _group(db, row.principal_id)
    return {"space": {"id": space.id, "name": space.name},
            "keeper": _name(_owner_id(space)) or space.owner, "mine": keeper,
            "group": {"id": group.id, "name": group.name} if group is not None else None,
            "goals": [_goal_row(g, me, keeper) for g in goals],
            "notes": [{"kind": n.kind, "text": n.text} for n in notes],
            "members": _members(db, row.principal_id, _owner_id(space)) if keeper else []}


def reachable(db, user: str) -> Dict[str, Any]:
    """The group spaces the person is in, not their own, and how many goals in
    each are handed to them."""
    from sqlalchemy import func
    from core.database import ApolloTask
    me = _me(user)
    out: List[Dict[str, Any]] = []
    seen = set()
    for row in grants.reaching(db, me, (KIND,)):
        if row.ref in seen or row.owner_id == me:
            continue
        seen.add(row.ref)
        space = _space(db, row.ref)
        if space is None or role_of(db, user, space) is None:
            continue
        mine = (db.query(func.count(ApolloTask.id))
                .filter(ApolloTask.owner == space.owner, ApolloTask.space_id == space.id,
                        ApolloTask.handed_to_id == me, ApolloTask.state != "done").scalar())
        group = _group(db, row.principal_id)
        out.append({"id": space.id, "name": space.name, "keeper": _name(_owner_id(space)) or space.owner,
                    "group": group.name if group is not None else "", "for_me": int(mine or 0)})
    out.sort(key=lambda s: (-s["for_me"], s["name"].lower()))
    return {"spaces": out}


# ── handing a goal to a member ──────────────────────────────────────────────

def hand_off(db, user: str, goal_id: Any, to: Any) -> Dict[str, Any]:
    """The keeper hands a goal in a group space to a member of the group, or
    takes it back (`to` empty)."""
    from src import notifications
    from src.apollo import tasks as T
    from src.events import record_access_audit
    goal = T.get(db, user, goal_id)
    if goal.parent_id:
        raise ApolloRefused("Hand off the goal, not one of its steps.", 409)
    space = _space(db, goal.space_id) if goal.space_id else None
    row = group_grant(db, space)
    if row is None or _sealed(db, space):
        raise ApolloRefused("Only a goal in a group space is handed to someone. Share its space "
                            "with a group first.", 409)
    if goal.sealed:
        raise ApolloRefused("This goal is sealed, so it stays yours.", 409)
    me = _me(user)
    who = str(to or "").strip().lower()
    if not who:
        if goal.handed_to_id:
            record_access_audit("goal_taken_back", actor=user, actor_id=me,
                                subject_id=goal.handed_to_id, group_id=row.principal_id,
                                detail={"goal": goal.id, "space": space.id})
        goal.handed_to_id = None
        return _goal_row(goal, me, True)
    them = _me(who)
    if not them:
        raise ApolloRefused("Name a member of the group, by their user name.")
    if them == me:
        raise ApolloRefused("It is yours already.")
    if grants.resolve(db, them, KIND, space.id, owner_id=_owner_id(space)) is None:
        raise ApolloRefused("They aren't in the group this space is shared with.", 409)
    goal.handed_to_id = them
    record_access_audit("goal_handed", actor=user, actor_id=me, subject=who, subject_id=them,
                        group_id=row.principal_id, detail={"goal": goal.id, "space": space.id})
    notifications.queue(db, [them], kind="goal", actor_id=me,
                        title=f"{user} handed you the goal {goal.title} in {space.name}"[:200],
                        body=goal.next_step or "", link="", subject=f"goal:{goal.id}")
    return _goal_row(goal, me, True)


def _handed(db, user: str, goal_id: Any):
    """A goal handed to this person, in a space still shared with them."""
    from core.database import ApolloTask
    me = _me(user)
    goal = (db.query(ApolloTask).filter(ApolloTask.id == str(goal_id or ""),
                                        ApolloTask.handed_to_id == (me or "")).first()) if me else None
    space = _space(db, goal.space_id) if goal is not None and goal.space_id else None
    if goal is None or goal.sealed or role_of(db, user, space) is None:
        raise ApolloRefused(NOT_HANDED, 404)
    return goal, space


def act(db, user: str, goal_id: Any, action: str, words: Any = None, *,
        auth_manager: Any = None) -> Dict[str, Any]:
    """What the member a goal was handed to does with it: `answer` its
    question, `start` it, `stop` it, or mark it `done` with what it came to.
    The goal stays its keeper's, so its runs go on as theirs. Answers
    `{goal, runs}`: the runs for the route to start."""
    from src.apollo import progress as P
    from src.apollo import runs
    from src.apollo import tasks as T
    if action not in ACTIONS:
        raise ApolloRefused("That isn't something to do with a goal.")
    goal, space = _handed(db, user, goal_id)
    owner = goal.owner
    me = _me(user)
    to_start: List[Any] = []
    why = ""
    text = str(words or "").strip()
    if action == "stop":
        runs.stopped(db, owner, goal.id)
    elif action == "done":
        T.update(db, owner, goal.id, {"state": "done", "outcome": f"{user}: {text}" if text else f"Done by {user}."})
    else:
        if action == "answer":
            if not text:
                raise ApolloRefused("Write the answer first.")
            goal = T.answer(db, owner, goal.id, f"{user} answered: {text}")
        elif goal.state == "done":
            raise ApolloRefused("This goal is done.", 409)
        P.started_by_person(db, goal)
        moved = getattr(goal, "_fleet_moved", None)
        if moved is not None:
            to_start += runs.prepare_all(db, owner, moved["start"], None)
        if goal.lead_agent and (moved is None or moved["run_this"]):
            run, why = runs.prepare(db, owner, goal, by_person=True, auth_manager=auth_manager)
            if run:
                to_start.append(run)
    db.flush()
    return {"goal": _goal_row(goal, me, False), "runs": to_start, "why": why,
            "_keeper": owner, "_restart_id": goal.restart_id}


# ── what a group's budget counts ────────────────────────────────────────────

def group_of_goal(db, goal) -> Optional[Any]:
    """The group whose budget a goal spends because its space is shared with
    that group and its keeper is still in the group; else None."""
    space = _space(db, getattr(goal, "space_id", None)) if getattr(goal, "space_id", None) else None
    row = group_grant(db, space)
    if row is None:
        return None
    keeper = _owner_id(space)
    if keeper not in grants._members_now(db, row.principal_id):
        return None
    return _group(db, row.principal_id)


# ── an account going away, and its export ──────────────────────────────────

def forget_account(account_id: Optional[str]) -> int:
    """An erased account's hand-offs come back to each goal's keeper."""
    from core.database import ApolloTask, SessionLocal
    if not account_id:
        return 0
    db = SessionLocal()
    try:
        n = (db.query(ApolloTask).filter(ApolloTask.handed_to_id == account_id)
             .update({ApolloTask.handed_to_id: None}, synchronize_session=False))
        db.commit()
        return int(n or 0)
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """For a person's own export: the goals handed to them now."""
    from core.database import ApolloTask, SessionLocal
    if not account_id:
        return []
    db = SessionLocal()
    try:
        rows = db.query(ApolloTask).filter(ApolloTask.handed_to_id == account_id,
                                           ApolloTask.sealed.isnot(True)).all()
        return [{"id": g.id, "title": g.title, "state": g.state, "space_id": g.space_id,
                 "keeper": _name(_me(g.owner)) or "Former member"} for g in rows]
    finally:
        db.close()
