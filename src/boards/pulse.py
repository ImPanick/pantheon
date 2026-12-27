# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo on the board, with nobody prompting: the triage pass, the autopilot
pulse and stall detection (`B2465`, Boards phase two).

The board has no runtime of its own (`src/boards/goals.py`): everything here
ends in the calls a person's press makes, acting as Apollo, so the board's
rules hold the same either way round.

- **Triage** (Suggest and Auto boards). A card that lands in the Inbox gets
  one pass: an open card with the same title is linked as its duplicate and
  left for the person; otherwise Apollo proposes who leads it, the roster's
  best fit (`src.apollo.lead.pick_lead`, word scoring, no model) or, with no
  fit, a lead written for the goal when it starts. On Auto the card then
  moves to Ready. A card is triaged once: its `triaged` event is the record.
- **The pulse** (Auto boards). The highest-ranked Ready cards with nothing
  blocking them start as Apollo goals, as far as there is room: the In
  progress column's WIP limit, the install's limit on agent runs at once
  (`agents_max_concurrent`), the board's budget and, on a board that spends
  a group's budget, the group's month (`src/group_budget.py`, `B2556`). A
  budget counts only tokens spent on API-billed models; local models are
  never capped.
- **The plan** (`src/boards/planning.py`, `B2710`). On an Agile board only the
  running sprint's cards start, and on a Waterfall one only cards whose phase
  is open. An Auto Agile board finishes a sprint that is over and starts the
  next. A story from an epic's plan gets its lead proposed when it reaches
  Ready, not in the Inbox, where the plan waits for a yes as a whole.
- **Stalls** (every board). A card whose goal reads Working with no sign of
  progress for `STALL_AFTER`, and whose run isn't in line or waiting for
  room, is flagged Stuck, which shows on the card and in
  Apollo's Needs you. Progress takes the flag back off.

- **QA** (every board). A card its goal put in Review has the model that
  built it checked for sight and its hand-off kept on the card; on Suggest
  and Auto boards a builder that can't see hands QA to a model that can
  (`src/boards/qa.py`). The tester's card starts like any Ready card.

- **Issues** (boards linked to a repository). Each round first brings new
  and changed issues on, at most every `issues.SYNC_EVERY` per board, then
  closes the issue of each card in Done whose QA passed, with a note on the
  fix (`issues.close_done`).

It runs every `PULSE_EVERY` seconds, jittered, on the copy that holds the
duties lease (`src/leader.py`), and at once when a card is filed or moved to
Ready (`nudge`).
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from src.boards import goals as G
from src.boards import planning as P
from src.boards import service as S
from src.boards.errors import BoardRefused
from src.utc_clock import utcnow_naive

logger = logging.getLogger(__name__)

PULSE_EVERY = 180.0
STALL_AFTER = timedelta(minutes=45)
#: Cards triaged on one board in one pulse; the rest wait for the next.
TRIAGE_PER_PULSE = 10
#: Goals started on one board in one pulse, on top of the room limits.
STARTS_PER_PULSE = 3
#: A goal whose run is in line, waiting for room or parked on a card is
#: waiting, not stalled (`src.apollo.runs.run_now`).
WAITING_RUNS = ("queued", "deferred", "asking")

_wake: Optional[asyncio.Event] = None
_loop: Optional[asyncio.AbstractEventLoop] = None


def apollo(board) -> S.Actor:
    """Apollo acting for the board's owner."""
    return S.Actor(person=board.owner, agent="apollo")


# ── triage ───────────────────────────────────────────────────────────────────

def _triaged_ids(db, board) -> set:
    from core.database import CardEvent
    rows = (db.query(CardEvent.card_id)
            .filter(CardEvent.board_id == board.id, CardEvent.kind == "triaged").all())
    return {r[0] for r in rows if r[0]}


def untriaged(db, board) -> List[Any]:
    """Inbox cards Apollo hasn't looked at, oldest first: no goal, no proposal,
    no `triaged` event."""
    from core.database import Card
    inbox = {c.id for c in S.columns_of(db, board) if c.kind == "inbox"}
    if not inbox:
        return []
    seen = _triaged_ids(db, board)
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.column_id.in_(inbox), Card.goal_id.is_(None))
            .order_by(Card.created_at, Card.number).all())
    # An epic is planned, not led, and its stories were sorted by its plan (`B2710`).
    return [c for c in rows if c.id not in seen and not c.proposal and c.kind != "epic"
            and c.source != P.SOURCE]


def lead_planned(db, board, *, pick=None) -> List[str]:
    """`B2710`. Suggest boards: a story an epic's plan filed gets its lead
    proposed once it is Ready, one press from starting."""
    from core.database import Card
    ready = {c.id for c in S.columns_of(db, board) if c.kind == "ready"}
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.column_id.in_(ready), Card.source == P.SOURCE,
                                  Card.goal_id.is_(None), Card.proposal.is_(None))
            .order_by(Card.rank, Card.number).all()) if ready else []
    seen = _triaged_ids(db, board) if rows else set()
    out = []
    for card in [c for c in rows if c.id not in seen and not S.blockers(db, c)][:TRIAGE_PER_PULSE]:
        found, why = _pick_for(board, card, pick)
        G.propose(db, apollo(board), card.id, lead_agent=(found or {}).get("id"), why=why)
        S.record(db, board, card, "triaged", apollo(board), lead=(found or {}).get("id"), moved=None)
        out.append(card.id)
    db.flush()
    return out


def _pick_for(board, card, pick=None):
    """The roster's best fit for a card, and why, in words."""
    if pick is None:
        from src.apollo.lead import pick_lead
        pick = pick_lead
    found = None
    try:
        found = pick(board.owner, _words(card))
    except Exception as err:   # a roster that can't be read is no lead, not a failed pass
        logger.debug("board triage: no lead for %s: %s", card.id, err)
    return found, (found or {}).get("why") or ("No saved agent fits this, so Apollo writes a lead "
                                               "for it when it starts.")


def _words(card) -> str:
    labels = " ".join(S._json_list(card.labels))
    return " ".join(x for x in (card.title, card.kind, labels, card.body or "") if x)


def triage(db, board, card, *, pick=None) -> Dict[str, Any]:
    """One pass over one Inbox card. Returns what Apollo did:
    `{"card", "duplicate", "lead", "moved"}`."""
    actor = apollo(board)
    out: Dict[str, Any] = {"card": card.id, "duplicate": None, "lead": None, "moved": None}
    dup = S.duplicate_of(db, board, card.title, skip=card.id)
    if dup is not None:
        S.link(db, actor, card.id, dup.id, "duplicates")     # a link already there is kept
        out["duplicate"] = dup.id
        S.record(db, board, card, "triaged", actor, duplicate=f"{board.key}-{dup.number}")
        return out
    found, why = _pick_for(board, card, pick)
    G.propose(db, actor, card.id, lead_agent=(found or {}).get("id"), why=why)
    out["lead"] = (found or {}).get("id")
    if board.autopilot == "auto":
        # `B2710`: on a board worked in sprints or phases, new work waits in the
        # Backlog to be planned; only what is in the running one is Ready.
        to = "backlog" if P.out_of_turn(db, board, card) else "ready"
        try:
            S.move_card(db, actor, card.id, to)
            db.flush()      # the session doesn't autoflush: the next card's WIP check counts this one
            out["moved"] = to
        except BoardRefused as refused:
            # Ready is at its WIP limit: the card waits in the Inbox, proposed.
            logger.debug("board triage: %s stays in the inbox: %s", card.id, refused)
    S.record(db, board, card, "triaged", actor, lead=out["lead"], moved=out["moved"])
    return out


# ── the pulse ────────────────────────────────────────────────────────────────

def spent(db, board) -> int:
    """Tokens the board's goals have spent on API-billed models (local models
    are never charged, `src.apollo.budget.charge`)."""
    from core.database import ApolloTask, Card
    ids = [r[0] for r in db.query(Card.goal_id).filter(Card.board_id == board.id,
                                                      Card.goal_id.isnot(None)).all()]
    if not ids:
        return 0
    return sum(int(t.spent_tokens or 0)
               for t in db.query(ApolloTask).filter(ApolloTask.id.in_(ids)).all())


def room(db, board) -> Dict[str, Any]:
    """How many goals may start now, and the first reason there's no more."""
    from src.agents.runtime import agent_runs_running, max_concurrent
    limits = [(STARTS_PER_PULSE, "")]
    col = S.column_for(db, board, "in_progress")
    if col.wip_limit:
        limits.append((col.wip_limit - S._open_in(db, col),
                       f"In progress is at its limit of {col.wip_limit}."))
    limits.append((max_concurrent() - agent_runs_running(db),
                   "Pantheon is running as many agents at once as it's set to."))
    if board.budget_tokens and spent(db, board) >= board.budget_tokens:
        limits.append((0, f"The board has used its {board.budget_tokens:,} tokens on paid models."))
    from src import group_budget          # `B2556`: a group's board spends its month
    ok, why = group_budget.room(db, group_budget.group_of_board(db, board))
    if not ok:
        limits.append((0, why))
    n, why = min(limits, key=lambda x: x[0])
    return {"free": max(0, n), "why": why if n <= 0 else ""}


def _last_kind(db, card) -> Optional[str]:
    from core.database import CardEvent
    row = (db.query(CardEvent.kind).filter(CardEvent.card_id == card.id)
           .order_by(CardEvent.seq.desc()).first())
    return row[0] if row else None


def startable(db, board) -> List[Any]:
    """Ready cards in rank order with no goal running and nothing blocking
    them, in the running sprint or an open phase when the board has those."""
    from core.database import Card
    ready = {c.id for c in S.columns_of(db, board) if c.kind == "ready"}
    if not ready:
        return []
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.column_id.in_(ready), Card.kind != "epic")
            .order_by(Card.rank, Card.number).all())
    out = []
    for c in rows:
        if P.out_of_turn(db, board, c):         # `B2710`
            continue
        goal = G._goal(db, c)
        if goal is not None and goal.state != "done":
            continue
        if S.blockers(db, c) or _last_kind(db, c) == "not_started":
            continue
        out.append(c)
    return out


def start_ready(db, board, *, auth_manager: Any = None) -> Dict[str, Any]:
    """Start what there's room for. Returns `{"runs", "started", "held"}`: the
    runs to launch once this is committed, the cards, and why the rest wait."""
    got: Dict[str, Any] = {"runs": [], "started": [], "held": ""}
    cards = startable(db, board)
    if not cards:
        return got
    space = room(db, board)
    if not space["free"]:
        got["held"] = space["why"]
        return got
    actor = apollo(board)
    for card in cards[:space["free"]]:
        try:
            # A savepoint per card: a goal made and then refused (no model, no
            # room) is rolled back with its card, and the rest still start.
            with db.begin_nested():
                done = G.delegate(db, actor, card.id, start=True, auth_manager=auth_manager)
        except Exception as err:
            # Said once on the card; it isn't tried again until someone touches it.
            words = getattr(err, "sentence", None) or str(err) or "It couldn't start."
            S.record(db, board, card, "not_started", actor, words=str(words)[:300])
            logger.info("board pulse: %s-%s didn't start: %s", board.key, card.number, err)
            continue
        got["started"].append(card.id)
        if done.get("run"):
            got["runs"].append(done["run"])
    return got


# ── stalls ───────────────────────────────────────────────────────────────────

def _last_sign(db, card, goal) -> Optional[datetime]:
    from core.database import CardEvent
    ev = (db.query(CardEvent.created_at).filter(CardEvent.card_id == card.id,
                                                CardEvent.kind != "stuck")
          .order_by(CardEvent.created_at.desc()).first())
    times = [t for t in (getattr(goal, "updated_at", None), ev[0] if ev else None) if t]
    return max(times) if times else None


def _run_status(db, goal) -> Optional[str]:
    from src.apollo import runs
    try:
        return runs.run_now(db, goal)["status"]
    except Exception as err:   # an unreadable run table reads as no run, never as waiting
        logger.debug("board stalls: no run status for %s: %s", goal.id, err)
        return None


def stalls(db, board, *, now: Optional[datetime] = None) -> Dict[str, List[str]]:
    """Flag Stuck what has shown no progress for `STALL_AFTER`, and take the
    flag back off what has moved since."""
    from core.database import Card
    now = now or utcnow_naive()
    out: Dict[str, List[str]] = {"stuck": [], "moving": []}
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.goal_id.isnot(None),
                                  Card.flag.in_(("working", "stuck"))).all())
    system = S.Actor(person=board.owner, system=True)
    for card in rows:
        goal = G._goal(db, card)
        if goal is None or goal.state != "working":
            continue
        last = _last_sign(db, card, goal)
        quiet = last is not None and now - last >= STALL_AFTER
        if card.flag == "working" and quiet and _run_status(db, goal) not in WAITING_RUNS:
            card.flag = "stuck"
            minutes = int(STALL_AFTER.total_seconds() // 60)
            S.record(db, board, card, "stuck", system, goal=goal.id,
                     words=f"No progress for {minutes} minutes. Open it to nudge or stop its goal.")
            out["stuck"].append(card.id)
        elif card.flag == "stuck" and not quiet:
            card.flag = "working"
            S.record(db, board, card, "moving", system, goal=goal.id)
            out["moving"].append(card.id)
    return out


def _proposed_models(db, board) -> Dict[str, Any]:
    """The models this board's proposed cards would start on, each with its
    endpoint."""
    from core.database import Card
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.goal_id.is_(None), Card.proposal.isnot(None)).all())
    return {model: url for model, url in map(G.proposed_model, rows) if model}


# ── one pass over every board ────────────────────────────────────────────────

def pass_board(db, board, *, auth_manager: Any = None, pick=None,
               now: Optional[datetime] = None) -> Dict[str, Any]:
    """Triage, start and check one board. Called with the board's own session."""
    out: Dict[str, Any] = {"triaged": [], "runs": [], "started": [], "held": "",
                           "stuck": [], "moving": [], "checked": [], "handed": []}
    from src.boards import qa as Q
    # The model servers are asked first, before this pass changes anything: a
    # change holds the board until the pass is done.
    if board.autopilot == "auto":
        for model, url in {None: None, **_proposed_models(db, board)}.items():
            G.ask_ahead(db, board.owner, model, url)
    seen = Q.look_ahead(db, board)
    if board.autopilot in ("suggest", "auto"):
        for card in untriaged(db, board)[:TRIAGE_PER_PULSE]:
            out["triaged"].append(triage(db, board, card, pick=pick))
    if board.autopilot == "suggest":
        out["planned"] = lead_planned(db, board, pick=pick)     # `B2710`
    if board.autopilot == "auto":
        out["sprint"] = P.roll_sprints(db, board, apollo(board))
        got = start_ready(db, board, auth_manager=auth_manager)
        out.update(runs=got["runs"], started=got["started"], held=got["held"])
    out.update(stalls(db, board, now=now))
    out.update(Q.pass_board(db, board, seen))
    return out


def pulse_once(*, auth_manager: Any = None) -> List[str]:
    """Every live board, each in its own transaction so one board's failure
    is that board's. Returns the runs to launch."""
    from core.database import Board, SessionLocal
    runs: List[str] = []
    db = SessionLocal()
    try:
        ids = [r[0] for r in db.query(Board.id).filter(Board.archived == False).all()]  # noqa: E712
    finally:
        db.close()
    for board_id in ids:
        db = SessionLocal()
        try:
            board = db.query(Board).filter(Board.id == board_id).first()
            if board is None:
                continue
            got = pass_board(db, board, auth_manager=auth_manager)
            db.commit()
            runs += got["runs"]
        except Exception as err:
            db.rollback()
            logger.warning("board pulse: board %s skipped this round: %s", board_id, err)
        finally:
            db.close()
    return runs


async def _launch(runs: List[str]) -> None:
    from src.apollo.tool import start_run
    for run in runs:
        try:
            await start_run(run)
        except Exception as err:   # the goal says why its run didn't start (`settle`)
            logger.info("board pulse: run %s didn't start: %s", run, err)


def nudge() -> None:
    """Pulse now rather than at the next round: a card was filed or moved to
    Ready. Safe from any thread; a no-op before the pulse starts."""
    loop, wake = _loop, _wake
    if loop is None or wake is None:
        return
    try:
        loop.call_soon_threadsafe(wake.set)
    except RuntimeError:
        pass        # the loop is closing with the process; the next start pulses anyway


async def pulse_loop(auth_manager: Any = None) -> None:
    """The pulse, for the life of the process, on the duties copy."""
    global _wake, _loop
    from src.jitter import jittered
    _loop = asyncio.get_running_loop()
    _wake = asyncio.Event()
    # The scheduler that runs goals starts beside this; the first round waits
    # for it rather than hand it a run it can't take yet.
    await asyncio.sleep(jittered(PULSE_EVERY / 6))
    while True:
        try:
            # Boards linked to a repository bring its new and changed issues
            # on first (`src/boards/issues.py`), every `SYNC_EVERY`, so this
            # round triages them.
            from src.boards.issues import close_done, sync_due
            await sync_due()
            # An issue's card in Done whose QA passed closes its issue, with
            # a note on the fix (the owner's ruling, 2026-12-10).
            await close_done()
        except Exception as err:
            logger.warning("board issue sync failed this round: %s", err)
        try:
            runs = await asyncio.to_thread(pulse_once, auth_manager=auth_manager)
            await _launch(runs)
        except Exception as err:
            logger.warning("board pulse failed this round: %s", err)
        try:
            await asyncio.wait_for(_wake.wait(), timeout=jittered(PULSE_EVERY))
        except asyncio.TimeoutError:
            pass        # the round came round on its own
        _wake.clear()
