# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2429`. Apollo under labels (plan decision 13, phase 7).

Apollo acts for one person, so it may reach that person's labeled chats, but
only under the labels' own policy, and whatever it makes from them carries
the labels. Until this module, Apollo and the fleet skipped labeled content
entirely (`B2413`).

One run, one scope. A turn in the person's Apollo chat, or a run of a goal's
lead, holds a `Scope` in a context variable: whose run it is, the chat its
words land in, the goal and agent, and the labels it has read so far. The
scope is one mutable object, so a read made inside a tool call (a worker
thread, a task) widens the run that called it, not a copy.

    open           every read of labeled content goes through `open_labeled`:
                   the chat must be the owner's (another person's stays "not
                   found"), a label whose strict key is missing keeps it
                   closed, and the read is a ``label_audit`` row naming the
                   run, goal and agent.
    widen          the run takes on the labels it read, and they only grow:
                   the chat it writes into is raised (`change_labels`, set by
                   ``apollo``), so its transcript is sealed under them, and
                   the run's turn policy and route guard become the stricter
                   of what they were and the labels' own (`current_policy`,
                   `current_guard` fold the scope in). Model locality, the
                   cloud notice, outside tools and shared memory all follow.
    inherit        a goal made under labels carries them, its chat is made
                   labeled, and every lead and teammate it hands work to
                   inherits the set (`src/apollo/tasks.py`, `fleet.py`).
    refuse         Brain, a Space's memory, the notebook and every chat that
                   does not hold the labels refuse what a labeled run writes
                   (`refuse_write`); a line Apollo keeps under labels goes to
                   label-private memory when the labels have it on.

Only the person takes a label off what Apollo made, through the same
confirmed removal as any chat.
"""
from __future__ import annotations

from src.owner_ids import owned as _owned  # `B2551`: account id first
import contextvars
import logging
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterator, Optional, Set

logger = logging.getLogger(__name__)

#: Said when a labeled run would write where its labels may not go.
WRITE_DOWN = ("This work has read content labeled {names}, so what it learned stays under "
              "those labels: it is not kept in {where}.")
#: Said when Apollo is asked for a labeled chat outside a scope it can widen.
NO_SCOPE = ("That chat carries a sensitivity label, and only your Apollo chat or a goal's "
            "lead may read it, under its labels.")
#: Said when a goal's run reaches for labels its goal does not hold.
GOAL_HOLDS = ("This goal's work reads only what its own labels cover, and that chat carries "
              "{names}. Ask Apollo in your Apollo chat to read it there.")
#: The cross-chat tools that write into another chat: a labeled run uses none
#: of them, because the chat they write into does not hold its labels.
WRITES_ELSEWHERE = frozenset({"send_to_session", "create_session", "manage_session",
                              "chat_with_model"})
#: What Apollo keeps in reach in its own chat once that chat carries labels:
#: its own tool, its fleet and the readers that open a chat under its labels.
APOLLO_REACH = frozenset({"apollo", "fleet", "read_chat", "list_sessions", "search_chats"})


@dataclass(eq=False)
class Scope:
    """One Apollo run's reach. ``labels`` only grows."""

    owner: str
    session_id: Optional[str] = None
    run: Optional[str] = None
    goal: Optional[str] = None
    agent: Optional[str] = None
    labels: Set[str] = field(default_factory=set)
    guard: Any = None
    #: True once a read in this run added labels (its chat was raised).
    widened: bool = False
    #: False for a goal's run: it reads within its goal's labels and never
    #: raises them (reaching further is the person's Apollo chat's call).
    may_widen: bool = True
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @property
    def label_set(self) -> Optional[str]:
        from src.label_policy import canonical_set
        return canonical_set(self.labels)

    def holds(self, label_set: Optional[str]) -> bool:
        """Whether this run holds every label of *label_set* (the clearance
        rule: read down, never up)."""
        from src.label_policy import parse_set
        return set(parse_set(label_set)) <= self.labels

    def audit_detail(self, **extra) -> dict:
        out = {"run": self.run, "goal": self.goal, "agent": self.agent,
               "into": self.session_id}
        out.update(extra)
        return {k: v for k, v in out.items() if v is not None}


_scope: contextvars.ContextVar[Optional[Scope]] = contextvars.ContextVar(
    "pantheon_apollo_label_scope", default=None
)


def current() -> Optional[Scope]:
    """The Apollo run in progress, or None outside one."""
    return _scope.get()


def labeled() -> bool:
    s = current()
    return bool(s and s.labels)


@contextmanager
def scope(owner: str, session_id: Optional[str] = None, *, label_set: Optional[str] = None,
          guard: Any = None, run: Optional[str] = None, goal: Optional[str] = None,
          agent: Optional[str] = None, may_widen: bool = True) -> Iterator[Scope]:
    """Run the work inside as one Apollo run for *owner*, writing into
    *session_id*, already holding *label_set* (the chat's own labels) under
    *guard*. *may_widen* False keeps the run within those labels."""
    from src.label_policy import parse_set
    held = Scope(owner=owner, session_id=session_id, run=run, goal=goal, agent=agent,
                 labels=set(parse_set(label_set)), guard=guard, may_widen=may_widen)
    token = _scope.set(held)
    try:
        yield held
    finally:
        try:
            _scope.reset(token)
        except ValueError:
            # Ended in another context (a streamed reply's generator closed
            # elsewhere); that context's copy goes with it.
            pass


def held_policy():
    """The turn policy the run's labels add (`src/nobody_mode.current_policy`
    folds it in), or None while it holds none."""
    s = current()
    if not s or not s.labels:
        return None
    from src.nobody_mode import KEPT_APART
    return KEPT_APART


def held_guard():
    """The route guard the run's labels add (`src/route_locality.current_guard`
    folds it in), or None."""
    s = current()
    return s.guard if s is not None else None


class LabelReachRefused(RuntimeError):
    """A labeled read or write the run may not make; ``sentence`` says why."""

    def __init__(self, sentence: str, status: int = 403):
        super().__init__(sentence)
        self.sentence = sentence
        self.status = status


def _names(db, label_set: Optional[str]) -> str:
    from src.chat_labels import _names_sentence, describe
    info = describe(db, label_set) or {}
    names = [x.get("name") for x in info.get("labels") or [] if isinstance(x, dict)]
    from src.label_policy import parse_set
    return _names_sentence(names or [k.replace("_", " ").title() for k in parse_set(label_set)])


def _audit(action: str, s: Scope, *, session_id: Optional[str], label_set: Optional[str],
           **detail) -> None:
    from src.events import record_label_audit
    from src.label_policy import parse_set
    record_label_audit(action, owner=s.owner, session_id=session_id,
                       labels=parse_set(label_set), actor="apollo",
                       detail=s.audit_detail(**detail))


def open_labeled(db, target_sid: str):
    """`apollo_open_labeled`: the one way an Apollo run reads a labeled chat.
    Returns the chat's row (main database). The chat must be the run's
    owner's; a label whose strict key is missing keeps it closed; the read is
    audited and widens the run (`widen`). Raises `LabelReachRefused`."""
    from core.database import Session as DbSession
    s = current()
    if s is None:
        raise LabelReachRefused(NO_SCOPE)
    row = (db.query(DbSession)
           .filter(DbSession.id == target_sid, _owned(DbSession, s.owner)).first())
    if row is None:
        raise LabelReachRefused("There is no chat with that id among yours.", 404)
    if not row.label_set:
        return row
    from src.label_key_health import locked_sentence
    locked = locked_sentence(db, row.label_set)
    if locked:
        _audit("apollo_read", s, session_id=target_sid, label_set=row.label_set,
               refused=True, why="key_missing")
        raise LabelReachRefused(locked, 423)
    if not s.may_widen and not s.holds(row.label_set):
        _audit("apollo_read", s, session_id=target_sid, label_set=row.label_set,
               refused=True, why="beyond_goal")
        raise LabelReachRefused(GOAL_HOLDS.format(names=_names(db, row.label_set)), 403)
    widen(db, row.label_set)
    _audit("apollo_read", s, session_id=target_sid, label_set=row.label_set)
    return row


def open_goal(db, task) -> None:
    """A run reaching a labeled goal's words (its brief, report, question):
    the same rule as a labeled chat. The person's Apollo chat takes on the
    goal's labels; a goal's run reads only goals its own labels cover. Does
    nothing for an unlabeled goal or outside a run (the person's own pane).
    Raises `LabelReachRefused`."""
    ls = getattr(task, "label_set", None)
    s = current()
    if not ls or s is None or s.holds(ls):
        return
    if getattr(task, "owner", None) != s.owner:
        raise LabelReachRefused("That task isn't one of yours.", 404)
    from src.label_key_health import locked_sentence
    locked = locked_sentence(db, ls)
    if locked:
        _audit("apollo_read", s, session_id=task.session_id, label_set=ls, refused=True,
               why="key_missing", opened_goal=task.id)
        raise LabelReachRefused(locked, 423)
    if not s.may_widen:
        _audit("apollo_read", s, session_id=task.session_id, label_set=ls, refused=True,
               why="beyond_goal", opened_goal=task.id)
        raise LabelReachRefused(GOAL_HOLDS.format(names=_names(db, ls)), 403)
    widen(db, ls)
    _audit("apollo_read", s, session_id=task.session_id, label_set=ls, opened_goal=task.id)


def widen(db, label_set: Optional[str]) -> None:
    """The run takes on *label_set*: its labels grow, the chat it writes into
    is raised to hold them, and its route guard becomes the labels' own (the
    stricter of the two)."""
    from src.label_policy import parse_set
    s = current()
    if s is None or not label_set:
        return
    with s._lock:
        new = set(parse_set(label_set)) - s.labels
        if not new:
            return
        s.labels |= new
        s.widened = True
    if s.session_id:
        from src.chat_labels import LabelRefused, change_labels
        try:
            change = change_labels(db, s.session_id, owner=s.owner, add=sorted(new),
                                   set_by="apollo")
        except LabelRefused as e:
            with s._lock:
                s.labels -= new
            raise LabelReachRefused(str(e), 409)
        _cache_labels(s.session_id, change.after)
        _audit("apollo_write", s, session_id=s.session_id, label_set=change.after,
               raised=sorted(new))
    from src.chat_labels import guard_for_set
    fresh = guard_for_set(db, s.label_set, session_id=s.session_id, owner=s.owner)
    s.guard = fresh.stricter(s.guard) if fresh is not None else s.guard


def _cache_labels(session_id: str, label_set: Optional[str]) -> None:
    """The chat's cached copy says its new labels, so the next turn's policy
    reads them without a database read."""
    try:
        from src.ai_interaction import get_session_manager
        sm = get_session_manager()
    except Exception:  # noqa: BLE001 — no manager in this process: the row is the record
        sm = None
    cached = getattr(sm, "sessions", {}).get(session_id) if sm is not None else None
    if cached is not None:
        cached.label_set = label_set or ""


def refuse_write(db, where: str) -> None:
    """Raise `LabelReachRefused` when a labeled run would write into *where*
    (Brain, a Space's memory, the notebook, an unlabeled chat)."""
    s = current()
    if s is None or not s.labels:
        return
    raise LabelReachRefused(WRITE_DOWN.format(names=_names(db, s.label_set), where=where), 409)


def may_write_into(label_set: Optional[str]) -> bool:
    """Whether a labeled run may write into a place that holds *label_set*:
    only one holding every label the run holds (no write down)."""
    s = current()
    if s is None or not s.labels:
        return True
    from src.label_policy import parse_set
    return s.labels <= set(parse_set(label_set))


def run_scopes(owner: Optional[str], session_id: Optional[str]):
    """`(policy, guard, label set)` for a scheduled run writing into
    *session_id* when that chat carries labels, else None. Reads the
    database: off the event loop."""
    if not session_id:
        return None
    from core.database import SessionLocal, Session as DbSession
    from src.chat_labels import guard_for_set
    db = SessionLocal()
    try:
        row = db.query(DbSession.label_set, DbSession.owner).filter(
            DbSession.id == session_id).first()
        if row is None or not row[0]:
            return None
        from src.nobody_mode import KEPT_APART
        return KEPT_APART, guard_for_set(db, row[0], session_id=session_id,
                                         owner=owner or row[1]), row[0]
    finally:
        db.close()


def visible(label_set: Optional[str]) -> bool:
    """Whether the run in progress may see a goal or chat holding *label_set*
    in a listing the model reads: an unlabeled one always; a labeled one only
    inside a scope (the person's Apollo chat sees it named, and reading it
    widens; a goal's run sees only what its labels cover)."""
    if not label_set:
        return True
    s = current()
    if s is None:
        return False
    return s.may_widen or s.holds(label_set)


def goal_labels(parent_set: Optional[str] = None) -> Optional[str]:
    """The labels a new goal carries: its parent's, joined by the run's own
    when it is made inside a labeled run. Labels only grow downward."""
    from src.label_policy import canonical_set, parse_set
    keys = set(parse_set(parent_set))
    s = current()
    if s is not None:
        keys |= s.labels
    return canonical_set(keys) if keys else None


def make_goal_chat(db, owner: str, label_set: str, *, name: str,
                   endpoint_url: Optional[str] = None, model: Optional[str] = None) -> str:
    """A labeled goal's own chat, made in the caller's transaction so the
    goal's sealed words and its chat's key land together: its labels, its
    data key, and its compartment when the labels are air-gapped. Its lead's
    runs write into it, so the transcript is sealed under the goal's labels.
    Raises `LabelReachRefused` for a label that can't be on."""
    import uuid
    from core.database import Session as DbSession, utcnow_naive
    from src.chat_labels import LabelRefused, apply_at_creation
    from src.label_policy import parse_set
    sid = str(uuid.uuid4())
    row = DbSession(id=sid, name=name, endpoint_url=endpoint_url or "", model=model or "",
                    rag=False, headers={}, owner=owner, folder="Tasks",
                    created_at=utcnow_naive(), updated_at=utcnow_naive())
    db.add(row)
    db.flush()
    try:
        apply_at_creation(db, row, parse_set(label_set), set_by="apollo")
    except LabelRefused as e:
        raise LabelReachRefused(str(e), 409)
    from core.label_stores import place_new_chat
    place_new_chat(db, row)
    s = current() or Scope(owner=owner)
    detail = s.audit_detail(made="goal_chat")

    def audited(_session):
        # Recorded once the chat is: the caller's transaction still holds
        # the write, and a chat rolled back was never made.
        from src.events import record_label_audit
        record_label_audit("create", owner=owner, session_id=sid, labels=parse_set(label_set),
                           actor="apollo", detail=detail)
    from sqlalchemy import event
    event.listen(db, "after_commit", audited, once=True)
    return sid


# ── sealing a goal's records (`core/database.py` installs these) ───────────

def task_chat_of_task(conn, orm_session, task) -> Optional[str]:
    """The chat whose key seals an Apollo goal's words: its own chat, when
    the goal carries labels; None (stored plain) otherwise."""
    if not task.__dict__.get("label_set", getattr(task, "label_set", None)):
        return None
    return task.__dict__.get("session_id", getattr(task, "session_id", None))


def task_chat_of_child(conn, orm_session, row) -> Optional[str]:
    """The same, for a record that hangs off a goal by ``task_id`` (its
    progress, its team's messages)."""
    task_id = row.__dict__.get("task_id", getattr(row, "task_id", None))
    if not task_id:
        return None
    memo = orm_session.info.setdefault("pantheon_goal_chats", {}) if orm_session is not None else {}
    if task_id in memo:
        return memo[task_id]
    from sqlalchemy import text
    from core.label_stores import main_connection
    found = main_connection(conn, orm_session).execute(
        text("SELECT session_id, label_set FROM apollo_tasks WHERE id = :t"),
        {"t": task_id}).first()
    sid = found[0] if found is not None and found[1] else None
    memo[task_id] = sid
    return sid


def cache_key_part() -> str:
    """What a provider cache key adds for the run in progress: its labels,
    so a labeled run never shares a cached prefix key with an unlabeled one
    (`src/prompt_cache.py`)."""
    s = current()
    if s is not None and s.labels:
        return "|labels:" + (s.label_set or "")
    from src.route_locality import current_guard
    g = current_guard()
    return "|labels:" + g.label_set if g is not None and g.label_set else ""


__all__ = ["APOLLO_REACH", "LabelReachRefused", "Scope", "WRITES_ELSEWHERE", "cache_key_part",
           "current", "goal_labels", "held_guard", "held_policy", "labeled", "make_goal_chat",
           "may_write_into", "open_goal", "open_labeled", "refuse_write", "run_scopes", "scope", "visible",
           "widen"]
