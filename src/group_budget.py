# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2556` · What a group's shared work spends, and who it was spent for.

Team collaboration plan, phase 5 (the owner, 2026-12-11: *"This is good.
Let's pass back and execute."*), and his ruling on who pays: the install has
one key per frontier provider, so cost is attributed, not split by key. Each
charge is logged to the person it was spent for and counted against their
group's budget, and local models are never counted.

* **A board spends a group's budget** when its owner names the group
  (`Board.group_id`) and is in that group now. Every goal on the board then
  counts against it: the ones a person hands on and the ones the pulse and
  autopilot start. An owner who has left the group spends no group's budget
  any more; the board falls back to its own per-goal budget.
* **A group space spends its group's budget** (`B2567`): a goal in a space
  its keeper shared with a group they are still in counts against that
  group, logged to the member the goal is handed to, or to the keeper.
* **The budget** (`Group.budget_tokens`) is tokens a calendar month (UTC) on
  API-billed models, set by an admin, since it is the install's money.
  `None` is no group cap; each goal's own cap still holds
  (`src.apollo.budget`).
* **The ledger** (`GroupSpend`) has a row a charge: the group, the person
  (the one who handed the card on, or the board's owner when Apollo started
  it), the tokens and the board. The group page shows the month's spend by
  person to the group's owners and managers and to admins.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

BUDGET_MAX = 10_000_000_000


class BudgetRefused(ValueError):
    def __init__(self, sentence: str, status: int = 400):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _now() -> datetime:
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


def month_start(now: Optional[datetime] = None) -> datetime:
    now = now or _now()
    return datetime(now.year, now.month, 1)


def check_budget(value: Any) -> Optional[int]:
    """A group's monthly budget, checked: `None` (no group cap) or a whole
    number of tokens."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise BudgetRefused("A budget is a number of tokens.")
    try:
        tokens = int(value)
    except (TypeError, ValueError):
        raise BudgetRefused("A budget is a number of tokens.")
    if tokens < 0:
        raise BudgetRefused("A budget can't be below zero.")
    return min(tokens, BUDGET_MAX)


def group_of_board(db, board) -> Optional[Any]:
    """The group whose budget the board spends: the one its owner named, if
    the owner is still in it and it is open; else None."""
    from core.database import Group, GroupMember
    gid = getattr(board, "group_id", None)
    if not gid:
        return None
    from src.owner_ids import account_id_of
    owner_id = getattr(board, "owner_id", None) or account_id_of(board.owner)
    if not owner_id:
        return None
    member = (db.query(GroupMember.id)
              .filter(GroupMember.group_id == gid, GroupMember.account_id == owner_id,
                      GroupMember.left_at.is_(None)).first())
    if member is None:
        return None
    group = db.query(Group).filter(Group.id == gid, Group.archived_at.is_(None)).first()
    return group


def spent(db, group_id: str, now: Optional[datetime] = None) -> int:
    from sqlalchemy import func
    from core.database import GroupSpend
    got = (db.query(func.coalesce(func.sum(GroupSpend.tokens), 0))
           .filter(GroupSpend.group_id == group_id, GroupSpend.created_at >= month_start(now)).scalar())
    return int(got or 0)


def room(db, group, now: Optional[datetime] = None) -> Tuple[bool, str]:
    """`(True, "")`, or `(False, sentence)` once the group's month is spent."""
    limit = getattr(group, "budget_tokens", None)
    if group is None or not limit:
        return True, ""
    used = spent(db, group.id, now)
    if used >= limit:
        return False, (f"The group {group.name} has used its {limit:,} tokens on paid models this "
                       f"month. An admin can raise its budget, or move the work to a local model.")
    return True, ""


def _board_of_goal(db, goal):
    from core.database import Board, Card
    card = db.query(Card).filter(Card.goal_id == goal.id).first()
    if card is None:
        return None
    return db.query(Board).filter(Board.id == card.board_id).first()


def _space_group(db, goal):
    """`B2567`: the group of the group space a goal is in, if its keeper is
    still in that group (`src.apollo.group_spaces`)."""
    from src.apollo import group_spaces
    return group_spaces.group_of_goal(db, goal)


def may_spend(db, goal, endpoint_url: Optional[str]) -> Tuple[bool, str]:
    """Whether a goal bound to a card, or in a group space, may spend on
    this endpoint, as far as that group is concerned. A local model always may."""
    from src.apollo.budget import billed
    if not billed(endpoint_url):
        return True, ""
    board = _board_of_goal(db, goal)
    group = group_of_board(db, board) if board is not None else None
    if group is None and board is None:
        group = _space_group(db, goal)
    return room(db, group) if group is not None else (True, "")


def charge(db, goal, tokens: int) -> int:
    """Log what a goal was just charged (already counted as paid by
    `src.apollo.budget.charge`) against its board's group, to the person the
    goal works for. Returns the tokens logged (0 when there's no group)."""
    if not tokens:
        return 0
    board = _board_of_goal(db, goal)
    group = group_of_board(db, board) if board is not None else None
    from core.database import GroupSpend
    from src.owner_ids import account_id_of
    if group is None and board is None:
        # `B2567`: a goal in a group space counts against that group, logged
        # to the member it is handed to, or its keeper.
        group = _space_group(db, goal)
        if group is None:
            return 0
        db.add(GroupSpend(group_id=group.id,
                          account_id=getattr(goal, "handed_to_id", None) or account_id_of(goal.owner),
                          tokens=int(tokens), source="space", ref=goal.space_id))
        return int(tokens)
    if group is None:
        return 0
    db.add(GroupSpend(group_id=group.id, account_id=account_id_of(goal.owner), tokens=int(tokens),
                      source="board", ref=board.id))
    return int(tokens)


def summary(db, group, auth, now: Optional[datetime] = None) -> Dict[str, Any]:
    """The month so far: the budget, what's spent, and by whom."""
    from sqlalchemy import func
    from core.database import GroupSpend
    rows = (db.query(GroupSpend.account_id, func.sum(GroupSpend.tokens))
            .filter(GroupSpend.group_id == group.id, GroupSpend.created_at >= month_start(now))
            .group_by(GroupSpend.account_id).all())
    people: List[Dict[str, Any]] = []
    for account_id, n in rows:
        name = auth.username_for_id(account_id) if account_id else None
        people.append({"username": name, "display_name": name or "Former member",
                       "former": not name, "tokens": int(n or 0)})
    people.sort(key=lambda p: -p["tokens"])
    used = sum(p["tokens"] for p in people)
    return {"budget_tokens": group.budget_tokens, "spent_tokens": used,
            "since": month_start(now).isoformat() + "Z", "by_person": people}


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """What was spent for this account, for its data export."""
    from core.database import GroupSpend, SessionLocal
    if not account_id:
        return []
    db = SessionLocal()
    try:
        return [{"group_id": r.group_id, "tokens": r.tokens, "source": r.source, "ref": r.ref,
                 "at": r.created_at.isoformat() if r.created_at else None}
                for r in db.query(GroupSpend).filter(GroupSpend.account_id == account_id)
                .order_by(GroupSpend.created_at).all()]
    finally:
        db.close()
