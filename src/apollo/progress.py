# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a goal's board shows of the work itself: its plan, its tokens, and
what the person said that the lead hasn't read yet.

The owner's test (2026-11-25): a goal "shows Working with 0 tokens, the plan
is just the goal, and nothing is handed off". Three of those were this:

  * **The plan.** A lead's `update_plan` call was turned into an event the
    scheduler dropped, so the board drew the goal's title as its whole plan.
    The checklist is kept here as the lead wrote it, and the board draws its
    steps, ticked as the lead ticks them.
  * **The tokens.** A goal counted tokens only as spend on a paid model, read
    from a table a scheduled run never writes to, so every goal read 0. Every
    run's tokens are counted here, whatever the model costs; the budget still
    counts only paid ones (`budget.charge`).
  * **The person's answer.** It was written into the task's next step, which
    starting the lead's run then wrote over, so the lead ran again without it.
    It waits here until a run of the lead has reported (`ran`).

One row per task (`core.database.ApolloProgress`), made on first write.
"""
from __future__ import annotations

import re
from typing import Any, Dict, List, Optional

from src.active_plan import STEP_BOX, TICKS

PLAN_MAX = 8192
STEP_MAX = 240
STEPS_MAX = 40
SAID_MAX = 4000
NOTE_MAX = 300

_STEP_RE = re.compile(STEP_BOX + r"\s*(.+?)\s*$")
#: A step the lead took out of its plan while it was open, kept under the
#: checklist (it opens with no box, so it is no step of the plan any more).
_DROPPED = "Left out: "
_PLAIN_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+(.+?)\s*$")


def _now():
    from src.utc_clock import utcnow_naive
    return utcnow_naive()


def row(db, task_id: Optional[str]):
    if not task_id:
        return None
    from core.database import ApolloProgress
    return db.query(ApolloProgress).filter(ApolloProgress.task_id == str(task_id)).first()


def ensure(db, task):
    """This task's row, made when it has none."""
    from core.database import ApolloProgress
    got = row(db, task.id)
    if got is None:
        got = ApolloProgress(task_id=task.id, owner=task.owner, tokens_in=0, tokens_out=0, runs=0,
                             said_read=False, kept_going=0, kept_going_idle=0, kept_going_done=0,
                             updated_at=_now())
        db.add(got)
        db.flush()
    return got


def steps(plan: Any, limit: Optional[int] = STEPS_MAX) -> List[Dict[str, Any]]:
    """A checklist's steps, in order: `[{"text", "done"}]`. A list written
    without boxes is read as steps not done yet, so a model that writes
    "1. Check the disk" still gives the board a plan. The board draws the first
    `limit` of them; what is still open is asked of them all (`left`)."""
    out: List[Dict[str, Any]] = []
    lines = str(plan or "").splitlines()
    boxed = any(_STEP_RE.match(line) for line in lines)
    for line in lines:
        m = _STEP_RE.match(line)
        if m:
            out.append({"text": m.group(2)[:STEP_MAX], "done": m.group(1) in TICKS})
        elif not boxed:
            p = _PLAIN_RE.match(line)
            if p:
                out.append({"text": p.group(1)[:STEP_MAX], "done": False})
        if limit is not None and len(out) >= limit:
            break
    return out


def left(db, task) -> tuple:
    """`(steps still open, how many steps)` of the plan this task's lead kept;
    `([], 0)` when it kept none."""
    listed = steps(getattr(row(db, getattr(task, "id", None)), "plan", None), None)
    return [s["text"] for s in listed if not s["done"]], len(listed)


def checklist(db, task, limit: int = 3000) -> str:
    """The kept plan as a checklist again (`- [x] step`), for the lead's next
    run to carry on from. Empty when it kept none."""
    listed = steps(getattr(row(db, getattr(task, "id", None)), "plan", None), None)
    out = "\n".join(f"- [{'x' if s['done'] else ' '}] {s['text']}" for s in listed)
    return out[:limit]


def set_plan(db, task, plan: Any) -> bool:
    """Keep the lead's checklist. False when it holds no step, which is not a
    plan: the one the board has stays."""
    text = str(plan or "").strip()[:PLAN_MAX]
    if not steps(text):
        return False
    got = ensure(db, task)
    gone = _left_out(got.plan, text)
    got.plan = "\n".join([text, *(_DROPPED + step for step in gone)])
    got.plan_at = got.updated_at = _now()
    db.flush()
    return True


def _same(text: Any) -> str:
    return " ".join(re.findall(r"\w+", str(text or "").lower()))


def _left_out(old: Any, new: str) -> List[str]:
    """The open steps `new` takes out of the `old` plan, with those taken out
    before that. A plan may be reworded as it is worked, so only as many count
    as the plan got shorter by; `update_plan` has already had each one named
    (`B1415`)."""
    before, after = steps(old, None), steps(new, None)
    kept = {_same(s["text"]) for s in after}
    gone = [line[len(_DROPPED):] for line in str(old or "").splitlines() if line.startswith(_DROPPED)]
    shorter = max(0, len(before) - len(after))
    gone += [s["text"] for s in before if not s["done"] and _same(s["text"]) not in kept][:shorter]
    return list(dict.fromkeys(g for g in gone if _same(g) not in kept))


def left_out(db, task) -> List[str]:
    """The steps this task's lead took out of its plan without doing them."""
    plan = getattr(row(db, getattr(task, "id", None)), "plan", None)
    return [line[len(_DROPPED):] for line in str(plan or "").splitlines() if line.startswith(_DROPPED)]


def written_since(db, task, when) -> bool:
    """Whether the kept plan was written after `when` (a run's start)."""
    at = getattr(row(db, getattr(task, "id", None)), "plan_at", None)
    return bool(when is not None and at is not None and at >= when)


def add_tokens(db, task, tokens_in: Any, tokens_out: Any) -> int:
    """Count a stretch of a run's tokens on the task. Answers their total."""
    try:
        i, o = max(0, int(tokens_in or 0)), max(0, int(tokens_out or 0))
    except (TypeError, ValueError):
        i = o = 0
    got = ensure(db, task)
    from src.apollo.budget import add_to
    add_to(got, tokens_in=i, tokens_out=o)
    got.updated_at = _now()
    db.flush()
    return i + o


def ran(db, task) -> None:
    """A run of the lead reported. It read what the person said (`said`), so
    that is cleared; nothing is stalled, so the note goes; and it is counted."""
    got = ensure(db, task)
    got.runs = int(got.runs or 0) + 1
    got.said = None
    got.asked = None
    got.said_read = False
    got.note = None
    got.updated_at = _now()
    db.flush()


def took(db, task, run_id: Any) -> None:
    """The report of this run of the lead was taken (`runs.report_landed`):
    it moved the goal on, or handed over to a run that reads what the person
    said. `runs.settle` reads it to tell a goal whose last run is over and
    said nothing from one whose next run is on its way."""
    if not run_id:
        return
    got = ensure(db, task)
    got.landed_run = str(run_id)
    db.flush()


def landed_run(db, task) -> Optional[str]:
    return getattr(row(db, getattr(task, "id", None)), "landed_run", None)


def say(db, task, said: Any, *, asked: Any = None) -> None:
    """What the person answered, for the lead's next run. `asked` is the
    question it answers when the lead wrote one: kept apart, because those
    are a model's words and these are the person's."""
    text = str(said or "").strip()[:SAID_MAX]
    got = ensure(db, task)
    got.said = text or None
    got.asked = (str(asked or "").strip()[:SAID_MAX] or None) if text else None
    got.said_read = False
    if text:
        restart(got)        # the person spoke: the lead's own tries count from here
    got.updated_at = _now()
    db.flush()


def restart(got) -> None:
    """The person started the lead again or spoke to it: the times it was
    sent back to its own plan (`runs.keep_going`) count from nothing."""
    got.kept_going = 0
    got.kept_going_idle = 0
    got.kept_going_done = 0


def started_by_person(db, task) -> None:
    """The person pressed Start, Run again or answered (`apollo_routes._start`)."""
    got = row(db, getattr(task, "id", None))
    if got is not None and (got.kept_going or got.kept_going_idle or got.kept_going_done):
        restart(got)
        db.flush()


def kept_going(db, task) -> int:
    """How many times the lead was sent back to its own plan since the person
    last spoke or started it."""
    return int(getattr(row(db, getattr(task, "id", None)), "kept_going", 0) or 0)


def said(db, task) -> str:
    got = row(db, getattr(task, "id", None))
    return (getattr(got, "said", None) or "").strip()


def asked(db, task) -> str:
    """The question what the person said answers, or "" when it answers none."""
    got = row(db, getattr(task, "id", None))
    return (getattr(got, "asked", None) or "").strip() if said(db, task) else ""


def heard(db, task) -> None:
    """A run of the lead was handed what the person said (`runs.apollo_plan_parts`)."""
    got = row(db, getattr(task, "id", None))
    if got is not None and got.said and not got.said_read:
        got.said_read = True
        db.flush()


def unheard(db, task) -> bool:
    """The person said something no run of the lead has been handed yet: they
    answered while the run that asked was still going. That run's last words
    are not the goal's report (`runs.report_landed`)."""
    got = row(db, getattr(task, "id", None))
    return bool(got is not None and (got.said or "").strip() and not got.said_read)


def note(db, task, text: Any) -> None:
    """Why no run is going, or None when one is (or the task says it itself)."""
    line = " ".join(str(text or "").split())[:NOTE_MAX] or None
    got = row(db, task.id)
    if got is None and line is None:
        return
    got = got or ensure(db, task)
    if got.note != line:
        got.note = line
        got.updated_at = _now()
        db.flush()


def to_dict(got) -> Dict[str, Any]:
    """The board's view of a task's row; a task with none reads as empty."""
    listed = steps(getattr(got, "plan", None))
    tin, tout = int(getattr(got, "tokens_in", 0) or 0), int(getattr(got, "tokens_out", 0) or 0)
    at = getattr(got, "plan_at", None)
    return {"plan": listed, "plan_done": sum(1 for s in listed if s["done"]),
            "plan_at": at.isoformat() + "Z" if at else None,
            "tokens_in": tin, "tokens_out": tout, "tokens": tin + tout,
            "runs": int(getattr(got, "runs", 0) or 0),
            "note": getattr(got, "note", None) or None}


def of(db, task_id: Optional[str]) -> Dict[str, Any]:
    return to_dict(row(db, task_id))


def for_tasks(db, task_ids) -> Dict[str, Dict[str, Any]]:
    """`{task id: to_dict}` for the ids that have a row, in one read."""
    ids = [str(i) for i in (task_ids or ()) if i]
    if not ids:
        return {}
    from core.database import ApolloProgress
    rows = db.query(ApolloProgress).filter(ApolloProgress.task_id.in_(ids)).all()
    return {r.task_id: to_dict(r) for r in rows}
