# SPDX-License-Identifier: AGPL-3.0-or-later
"""How a board's work is planned: epics and stories, sprints and phases (`B2710`).

The owner, 2026-12-24, passing on a buddy's list (Agile, Waterfall, Stories,
Calendar, Epic, Sprint): "make something meaningful in Pantheon for it". So
the words are things a board does, for the person and for Apollo alike, and
the board that was there is what they are built on: an epic and a story are
cards, a story's epic is its `parent_id`, and what waits on what is the
`blocks` link boards already had.

**The way of working** is the board's (`Board.method`):

- `flow` (NULL, and every board made before this): cards move as they're
  ready. Nothing here changes such a board.
- `agile`: work is done in sprints. One sprint runs at a time, Autopilot
  starts only its cards, and what a sprint doesn't finish goes on to the next.
- `waterfall`: work is done in phases, in order. A phase opens when the one
  before it is finished, and it is finished when its cards are done; until
  then nobody, person or agent, works its cards.

A sprint and a phase are one row, `BoardStage`: a name, a goal, days, a state.

**An epic** is a card that is never worked itself: it isn't in a column, isn't
counted against a WIP limit, isn't triaged, started or sent to QA. Its stories
are, and its progress is theirs. It closes when they are done, by a person.

**A plan is a draft until a person uses it.** `plan_epic` files an epic and
its stories in one call. An agent's stories wait in the Inbox under an epic
whose `proposal` says so; a person's press (`use_plan`) puts them to work, and
`drop_plan` takes them away. On an Auto board Apollo's plan is used at once,
as its triage is.

Dates are calendar days at midnight UTC, as a card's `due` is.
"""

from __future__ import annotations

import json
import math
import uuid
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from src.boards.errors import BoardRefused
from src.utc_clock import utcnow_naive

METHODS = ("flow", "agile", "waterfall")
STAGE_KIND = {"agile": "sprint", "waterfall": "phase"}
STAGE_STATES = ("planned", "active", "done")
#: The phases a Waterfall board starts with, and how many days each gets.
PHASES = (("Requirements", 7), ("Design", 7), ("Build", 21), ("Test", 7), ("Launch", 3))
SPRINT_DAYS = 14
DAYS_MAX = 366
STAGES_MAX = 60
POINTS_MAX = 100
STORIES_MAX = 30
#: Plans one agent files on one board in an hour. Its stories don't count
#: against its cards an hour: a plan is one thing to say yes or no to.
PLANS_PER_HOUR = 6
#: A story filed by a plan (`Card.source`).
SOURCE = "epic"
DOING = ("in_progress", "review")
#: Finished sprints the board's usual pace is read from.
PACE_OF = 3


def _S():
    """`service` imports this module's names, so it is imported when used."""
    from src.boards import service
    return service


# ── days ─────────────────────────────────────────────────────────────────────

def today() -> datetime:
    return utcnow_naive().replace(hour=0, minute=0, second=0, microsecond=0)


def _day(value: Any, what: str) -> Optional[datetime]:
    if value in (None, ""):
        return None
    if not isinstance(value, datetime):
        try:
            value = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            raise BoardRefused(f"{what} is a date, like 2026-12-24.")
    return value.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)


def _ymd(when: Optional[datetime]) -> Optional[str]:
    return when.strftime("%Y-%m-%d") if when else None


def _days(value: Any, default: int, what: str = "A length") -> int:
    if value in (None, ""):
        return default
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise BoardRefused(f"{what} is a whole number of days.")
    if not 1 <= n <= DAYS_MAX:
        raise BoardRefused(f"{what} is between 1 and {DAYS_MAX} days.")
    return n


def points(value: Any) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        n = int(value)
    except (TypeError, ValueError):
        raise BoardRefused("Points are a whole number: 1 is tiny, 8 is big.")
    if not 0 <= n <= POINTS_MAX:
        raise BoardRefused(f"Points are between 0 and {POINTS_MAX}.")
    return n


# ── the board's way of working ───────────────────────────────────────────────

def method_of(board) -> str:
    m = getattr(board, "method", None)
    return m if m in STAGE_KIND else "flow"


def method(value: Any) -> str:
    v = str(value or "flow").strip().lower()
    v = {"kanban": "flow", "scrum": "agile", "sprints": "agile", "phases": "waterfall"}.get(v, v)
    if v not in METHODS:
        raise BoardRefused("A board works one of three ways: " + ", ".join(METHODS) + ".")
    return v


def sprint_days(board) -> int:
    return int(getattr(board, "sprint_days", None) or SPRINT_DAYS)


def _word(board) -> str:
    """What the board calls a stage; a Flow board has none."""
    kind = STAGE_KIND.get(method_of(board))
    if not kind:
        raise BoardRefused("This board is on Flow, which has no sprints or phases. Its owner can set "
                           "it to Agile or Waterfall in Board settings.", 409)
    return kind


def stages_of(db, board) -> List[Any]:
    """The board's sprints or phases, in order; none on a Flow board."""
    from core.database import BoardStage
    kind = STAGE_KIND.get(method_of(board))
    if not kind:
        return []
    return (db.query(BoardStage).filter(BoardStage.board_id == board.id, BoardStage.kind == kind)
            .order_by(BoardStage.position, BoardStage.created_at).all())


def active_stage(db, board):
    return next((s for s in stages_of(db, board) if s.state == "active"), None)


def set_method(db, actor, board, value: Any) -> str:
    """Put a board on a way of working. A board with no sprints or phases yet
    gets its first ones, so the plan has somewhere to start. What another way
    of working left behind is kept, and comes back with it."""
    m = method(value)
    board.method = None if m == "flow" else m
    db.flush()
    if m == "agile" and not stages_of(db, board):
        _new_stage(db, board, "sprint", "Sprint 1", days=sprint_days(board), position=0)
    if m == "waterfall" and not stages_of(db, board):
        for i, (name, days) in enumerate(PHASES):
            _new_stage(db, board, "phase", name, days=days, position=i)
    db.flush()
    return m


def _new_stage(db, board, kind: str, name: str, *, days: int, position: int, goal: Any = None,
               starts_on: Any = None, ends_on: Any = None):
    from core.database import BoardStage
    row = BoardStage(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner, kind=kind, name=name,
                     goal=goal, position=position, state="planned", days=days,
                     starts_on=starts_on, ends_on=ends_on)
    db.add(row)
    return row


def stage_for(db, board, which: Any):
    """A sprint or phase by id, name, number ("2", "Sprint 2") or place
    ("current", "next")."""
    word = _word(board)
    rows = stages_of(db, board)
    want = " ".join(str(which or "").split())
    if not want:
        raise BoardRefused(f"Which {word}? " + _names(rows))
    low = want.lower()
    for s in rows:
        if s.id == want or s.name.lower() == low:
            return s
    if low in ("current", "active", "running", f"this {word}", f"current {word}"):
        hit = next((s for s in rows if s.state == "active"), None)
        if hit is None:
            raise BoardRefused(f"No {word} is running.", 404)
        return hit
    if low in ("next", f"next {word}"):
        hit = next((s for s in rows if s.state == "planned"), None)
        if hit is None:
            raise BoardRefused(f"No {word} is planned next.", 404)
        return hit
    number = low[len(word):].strip() if low.startswith(word) else low
    if number.isdigit() and 1 <= int(number) <= len(rows):
        return rows[int(number) - 1]
    raise BoardRefused(f"This board has no {word} called “{want[:60]}”. " + _names(rows), 404)


def _names(rows: Iterable[Any]) -> str:
    names = ", ".join(s.name for s in rows)
    return f"It has: {names}." if names else "It has none yet."


# ── when each one runs ───────────────────────────────────────────────────────

def schedule(rows: List[Any], now: Optional[datetime] = None) -> Dict[str, tuple]:
    """`{stage id: (first day, last day)}`. A finished stage ran when it ran and
    a running one ends when it is set to, or today once that has passed. A
    planned one follows the one before it for its own length, or keeps the
    days a person set as long as they are still ahead: so a phase that runs
    late moves every phase after it."""
    now = now or today()
    out: Dict[str, tuple] = {}
    free = now                                  # the first day nothing before it holds
    one = timedelta(days=1)
    for s in rows:
        if s.state == "done":
            last = _day(s.finished_at or s.ends_on, "A date") or now
            first = s.starts_on or last
            out[s.id] = (min(first, last), last)
            free = now
            continue
        if s.state == "active":
            first = s.starts_on or now
            last = max(s.ends_on or first + timedelta(days=int(s.days or 1) - 1), now)
            out[s.id] = (first, last)
            free = last + one
            continue
        first = max(s.starts_on, free) if s.starts_on else free
        last = s.ends_on if s.ends_on and s.ends_on >= first else first + timedelta(days=int(s.days or 1) - 1)
        out[s.id] = (first, last)
        free = last + one
    return out


# ── sums ─────────────────────────────────────────────────────────────────────

def is_epic(card) -> bool:
    return getattr(card, "kind", None) == "epic"


def rollup(cards: Iterable[Any], kinds: Dict[str, str]) -> Dict[str, Any]:
    """What a set of cards adds up to. `unit` is what to measure by: points
    once any card has them, else cards."""
    cards = [c for c in cards if not c.archived and not is_epic(c)]
    done = [c for c in cards if kinds.get(c.column_id) == "done"]
    doing = [c for c in cards if kinds.get(c.column_id) in DOING]
    pts = sum(int(c.points or 0) for c in cards)
    return {"total": len(cards), "done": len(done), "doing": len(doing),
            "points": pts, "points_done": sum(int(c.points or 0) for c in done),
            "unpointed": sum(1 for c in cards if c.points is None),
            "unit": "points" if pts else "cards"}


def pace(rows: Iterable[Any]) -> Optional[Dict[str, Any]]:
    """What the last finished sprints got done on average, or None before one has."""
    sums = []
    for s in rows:
        if s.state == "done" and s.kind == "sprint" and s.summary:
            try:
                sums.append(json.loads(s.summary))
            except (TypeError, ValueError):
                continue
    sums = sums[-PACE_OF:]
    if not sums:
        return None
    n = len(sums)
    return {"sprints": n, "points": round(sum(int(x.get("points_done") or 0) for x in sums) / n),
            "cards": round(sum(int(x.get("done") or 0) for x in sums) / n)}


def burn(stage, cards: List[Any], kinds: Dict[str, str], first: datetime, last: datetime,
         now: Optional[datetime] = None) -> List[Dict[str, Any]]:
    """What was left at the end of each day of a running sprint so far, by its
    unit (`rollup`)."""
    now = now or today()
    cards = [c for c in cards if not c.archived and not is_epic(c)]
    by_points = any(c.points for c in cards)

    def size(c) -> int:
        return int(c.points or 0) if by_points else 1
    out, day = [], first
    while day <= min(now, last):
        end = day + timedelta(days=1)
        left = sum(size(c) for c in cards
                   if not (kinds.get(c.column_id) == "done" and c.done_at and c.done_at < end))
        out.append({"day": _ymd(day), "left": left})
        day = end
    return out


def stage_dicts(db, board, cards: List[Any], cols: List[Any]) -> List[Dict[str, Any]]:
    """Every sprint or phase as the page and the tool read it."""
    rows = stages_of(db, board)
    if not rows:
        return []
    now = today()
    kinds = {c.id: c.kind for c in cols}
    when = schedule(rows, now)
    by: Dict[str, List[Any]] = {}
    for c in cards:
        if c.stage_id:
            by.setdefault(c.stage_id, []).append(c)
    usual = pace(rows)
    out = []
    for s in rows:
        first, last = when[s.id]
        got = rollup(by.get(s.id, []), kinds)
        late = max(0, (now - s.ends_on).days) if s.state == "active" and s.ends_on else 0
        d = {"id": s.id, "kind": s.kind, "name": s.name, "goal": s.goal, "state": s.state,
             "position": s.position, "days": int(s.days or 1), "from": _ymd(first), "to": _ymd(last),
             "starts_on": _ymd(s.starts_on), "ends_on": _ymd(s.ends_on),
             "days_left": max(0, (last - now).days) if s.state == "active" and not late else None,
             "late_days": late,
             "slip_days": (last - s.baseline_on).days if s.baseline_on and s.state != "done" else 0,
             **got}
        if s.state == "active" and s.kind == "sprint":
            d["burn"] = burn(s, by.get(s.id, []), kinds, first, last, now)
        if s.state == "planned" and s.kind == "sprint" and usual:
            most = usual["points"] if got["unit"] == "points" else usual["cards"]
            size = got["points"] if got["unit"] == "points" else got["total"]
            d["over_pace"] = most > 0 and size > math.ceil(most * 1.2)
        if s.summary:
            try:
                d["summary"] = json.loads(s.summary)
            except (TypeError, ValueError):
                d["summary"] = None
        out.append(d)
    return out


def epic_dict(epic, stories: List[Any], kinds: Dict[str, str], *, goal_state: Optional[str] = None) -> Dict[str, Any]:
    """An epic's progress, which is its stories': the sums, and a state
    (`draft`, `planning`, `empty`, `todo`, `doing`, `finished` or `done`)."""
    got = rollup(stories, kinds)
    if kinds.get(epic.column_id) == "done":
        state = "done"
    elif goal_state and goal_state != "done":
        state = "planning"
    elif is_draft(epic):
        state = "draft"
    elif not got["total"]:
        state = "empty"
    elif got["done"] == got["total"]:
        state = "finished"
    else:
        state = "doing" if got["done"] or got["doing"] else "todo"
    return {"state": state, **got}


# ── what a stage lets a card do ──────────────────────────────────────────────

def shut(db, board, card) -> str:
    """Why nobody may work this card yet, or "": on a Waterfall board, its
    phase hasn't opened."""
    if method_of(board) != "waterfall" or not card.stage_id:
        return ""
    rows = stages_of(db, board)
    mine = next((s for s in rows if s.id == card.stage_id), None)
    if mine is None or mine.state != "planned":
        return ""
    before = next((s for s in rows if s.state == "active"), None) or next(
        (s for s in rows if s.state == "planned"), None)
    if before is None or before.id == mine.id:
        return f"{mine.name} hasn't started. Start it from the board's plan first."
    if before.state == "planned":
        return f"The plan hasn't started. Start {before.name} from the board's plan first."
    return (f"{mine.name} opens when {before.name} is finished. Finish it first, or move this card to "
            f"{before.name}.")


def out_of_turn(db, board, card) -> str:
    """Why Autopilot may not start this card, or "": it isn't in the running
    sprint, or its phase isn't open."""
    m = method_of(board)
    if m == "flow":
        return ""
    running = active_stage(db, board)
    if m == "agile":
        if running is None:
            return "No sprint is running, so Apollo starts nothing yet."
        return "" if card.stage_id == running.id else f"It isn't in {running.name}, the running sprint."
    if not card.stage_id:
        return "It isn't in a phase, so Apollo doesn't know when to start it."
    return shut(db, board, card)


def place(db, actor, board, card, which: Any) -> Optional[str]:
    """Put a card in a sprint or phase, or in none. Returns the stage's name.
    An agent plans what comes next; only on an Auto board does it change the
    sprint or phase that is running."""
    if which in (None, ""):
        if actor.is_agent and card.stage_id:
            _leave_running_alone(db, board, card.stage_id)
        card.stage_id = None
        return None
    if is_epic(card):
        raise BoardRefused(f"An epic isn't in a {_word(board)}; its stories are.", 409)
    stage = stage_for(db, board, which)
    if stage.id == card.stage_id:
        return stage.name
    if stage.state == "done":
        raise BoardRefused(f"{stage.name} is finished. Pick one that is running or planned.", 409)
    if actor.is_agent:
        _leave_running_alone(db, board, stage.id)
        if card.stage_id:
            _leave_running_alone(db, board, card.stage_id)
    kind = _S()._column_kind(db, card)
    if method_of(board) == "waterfall" and stage.state == "planned" and kind in DOING:
        raise BoardRefused(f"This card is being worked on, and {stage.name} hasn't opened yet.", 409)
    card.stage_id = stage.id
    return stage.name


def _leave_running_alone(db, board, stage_id: str) -> None:
    running = active_stage(db, board)
    if running is not None and running.id == stage_id and board.autopilot != "auto":
        raise BoardRefused(f"{running.name} is running, so what is in it is the person's call. "
                           "Plan the next one, or say what you'd change.", 403)


def feed(db, board, actor, stage, cards: Optional[List[Any]] = None) -> int:
    """Bring a running stage's waiting cards (Inbox, Backlog) to Ready, as far
    as Ready's limit lets them. A draft plan's stories stay where they are."""
    from core.database import Card
    S = _S()
    if cards is None:
        cards = (db.query(Card).filter(Card.board_id == board.id, Card.stage_id == stage.id,
                                       Card.archived == False)  # noqa: E712
                 .order_by(Card.rank, Card.number).all())
    drafts = draft_ids(db, board)
    ready = S.column_for(db, board, "ready")
    n = 0
    for c in cards:
        here = S._column_kind(db, c)
        if is_epic(c) or here not in ("inbox", "backlog") or c.parent_id in drafts:
            continue
        try:
            S._check_wip(db, ready)
        except BoardRefused:
            break
        c.column_id = ready.id
        c.rank = S._bottom_rank(db, ready)
        c.updated_at = utcnow_naive()
        S.record(db, board, c, "moved", actor, **{"from": here, "to": "ready", "column": ready.name})
        db.flush()              # the next card's limit counts this one
        n += 1
    return n


# ── sprints and phases ───────────────────────────────────────────────────────

def _may_plan(actor) -> None:
    if actor.is_agent and not actor.is_apollo:
        raise BoardRefused("Apollo plans sprints and phases. Ask it, or do it from the board.", 403)


def _may_run(actor, board, word: str, what: str) -> None:
    """Starting and finishing are the person's, except sprints on an Auto board."""
    if not actor.is_agent:
        return
    if actor.is_apollo and board.autopilot == "auto" and word == "sprint":
        return
    raise BoardRefused(f"{what} a {word} is the person's call"
                       + (", unless the board is on Auto." if word == "sprint" else "."), 403)


def add_stage(db, actor, board_id: Any, *, name: Any = None, goal: Any = None, days: Any = None,
              starts_on: Any = None, ends_on: Any = None):
    S = _S()
    _may_plan(actor)
    board = S.board_for(db, actor, board_id, need="editor")
    word = _word(board)
    rows = stages_of(db, board)
    if len(rows) >= STAGES_MAX:
        raise BoardRefused(f"A board keeps {STAGES_MAX} {word}s at most.", 409)
    name = S._line(name, S.NAME_MAX, f"A {word}'s name") or f"{word.title()} {len(rows) + 1}"
    if any(s.name.lower() == name.lower() for s in rows):
        raise BoardRefused(f"There's already a {word} called {name}.", 409)
    first, last = _day(starts_on, "A start"), _day(ends_on, "An end")
    if first and last and last < first:
        raise BoardRefused("It ends before it starts.")
    stage = _new_stage(db, board, word, name, goal=S._text(goal, 2000, "A goal"),
                       days=_days(days, sprint_days(board) if word == "sprint" else 7),
                       position=max((s.position for s in rows), default=-1) + 1,
                       starts_on=first, ends_on=last)
    S.record(db, board, None, "stage_added", actor, stage=name, kind=word)
    db.flush()
    return stage


def update_stage(db, actor, board_id: Any, which: Any, fields: Dict[str, Any]):
    S = _S()
    _may_plan(actor)
    board = S.board_for(db, actor, board_id, need="editor")
    stage = stage_for(db, board, which)
    fields = fields if isinstance(fields, dict) else {}
    word = stage.kind
    may = {"planned": {"name", "goal", "days", "starts_on", "ends_on", "position"},
           "active": {"name", "goal", "ends_on"}, "done": {"name", "goal"}}[stage.state]
    unknown = set(fields) - may
    if unknown:
        raise BoardRefused(f"{stage.name} is {({'planned': 'planned', 'active': 'running', 'done': 'finished'})[stage.state]}, "
                           f"so its {sorted(unknown)[0].replace('_', ' ')} doesn't change.", 409)
    if actor.is_agent:
        _leave_running_alone(db, board, stage.id)
    if "name" in fields:
        name = S._line(fields["name"], S.NAME_MAX, f"A {word}'s name", required=True)
        if any(s.id != stage.id and s.name.lower() == name.lower() for s in stages_of(db, board)):
            raise BoardRefused(f"There's already a {word} called {name}.", 409)
        stage.name = name
    if "goal" in fields:
        stage.goal = S._text(fields["goal"], 2000, "A goal")
    if "days" in fields:
        stage.days = _days(fields["days"], stage.days)
    if "starts_on" in fields:
        stage.starts_on = _day(fields["starts_on"], "A start")
    if "ends_on" in fields:
        stage.ends_on = _day(fields["ends_on"], "An end")
        if stage.state == "active" and stage.ends_on is None:
            raise BoardRefused("A running one keeps an end date.")
    if stage.starts_on and stage.ends_on and stage.ends_on < stage.starts_on:
        raise BoardRefused("It ends before it starts.")
    if "position" in fields:
        rows = stages_of(db, board)
        open_from = sum(1 for s in rows if s.state != "planned")
        rest = [s for s in rows if s.id != stage.id]
        try:
            at = max(open_from, min(int(fields["position"]), len(rest)))
        except (TypeError, ValueError):
            raise BoardRefused("A position is a whole number.")
        rest.insert(at, stage)
        for i, s in enumerate(rest):
            s.position = i
    stage.updated_at = utcnow_naive()
    S.record(db, board, None, "stage_changed", actor, stage=stage.name, fields=sorted(fields))
    return stage


def remove_stage(db, actor, board_id: Any, which: Any) -> None:
    """Only one that hasn't started goes; its cards stay, in none."""
    from core.database import Card
    S = _S()
    S._no_agents(actor, "removes a sprint or phase")
    board = S.board_for(db, actor, board_id, need="editor")
    stage = stage_for(db, board, which)
    if stage.state != "planned":
        raise BoardRefused(f"{stage.name} has run, so it stays in the board's record.", 409)
    for c in db.query(Card).filter(Card.board_id == board.id, Card.stage_id == stage.id).all():
        c.stage_id = None
    S.record(db, board, None, "stage_removed", actor, stage=stage.name)
    db.delete(stage)
    db.flush()


def start_stage(db, actor, board_id: Any, which: Any = "next") -> Dict[str, Any]:
    """Start a sprint, or open the plan's next phase. Its waiting cards go to
    Ready. Returns `{"stage", "ready", "waiting"}`: how many came to Ready and
    how many its limit kept back."""
    from core.database import Card
    S = _S()
    board = S.board_for(db, actor, board_id, need="editor")
    word = _word(board)
    _may_run(actor, board, word, "Starting")
    rows = stages_of(db, board)
    running = next((s for s in rows if s.state == "active"), None)
    if running is not None:
        raise BoardRefused(f"{running.name} is still running. Finish it first.", 409)
    stage = stage_for(db, board, which or "next")
    if stage.state != "planned":
        raise BoardRefused(f"{stage.name} is finished.", 409)
    planned = [s for s in rows if s.state == "planned"]
    if word == "phase" and planned and planned[0].id != stage.id:
        raise BoardRefused(f"{planned[0].name} comes before {stage.name}.", 409)
    cards = (db.query(Card).filter(Card.board_id == board.id, Card.stage_id == stage.id,
                                   Card.archived == False)  # noqa: E712
             .order_by(Card.rank, Card.number).all())
    if word == "sprint" and not cards:
        raise BoardRefused(f"{stage.name} is empty. Put the cards you want done into it first.", 409)
    now = today()
    if word == "phase" and not any(s.state == "done" for s in rows):
        # The plan starts: this is the plan a late one is measured against.
        for s, (_first, last) in ((s, schedule(rows, now)[s.id]) for s in rows):
            s.baseline_on = last
    if word == "sprint" and planned[0].id != stage.id:
        order = [s for s in rows if s.state != "planned"] + [stage] + [s for s in planned if s.id != stage.id]
        for i, s in enumerate(order):
            s.position = i
    stage.state = "active"
    stage.started_at = utcnow_naive()
    stage.starts_on = now
    if not stage.ends_on or stage.ends_on < now:
        stage.ends_on = now + timedelta(days=int(stage.days or 1) - 1)
    S.record(db, board, None, "stage_started", actor, stage=stage.name, kind=word, ends=_ymd(stage.ends_on))
    db.flush()
    n = feed(db, board, actor, stage, cards)
    waiting = sum(1 for c in cards if S._column_kind(db, c) in ("inbox", "backlog"))
    return {"stage": stage, "ready": n, "waiting": waiting}


def finish_stage(db, actor, board_id: Any, which: Any = "current", *, carry: Any = "next") -> Dict[str, Any]:
    """Finish a sprint: what it got done is kept, and what it didn't goes on to
    the next sprint (`carry` `next`, made if there is none) or back to the
    backlog. Finish a phase: its cards must be done, and the next one opens."""
    from core.database import Card
    S = _S()
    board = S.board_for(db, actor, board_id, need="editor")
    word = _word(board)
    _may_run(actor, board, word, "Finishing")
    stage = stage_for(db, board, which or "current")
    if stage.state != "active":
        raise BoardRefused(f"{stage.name} isn't running.", 409)
    cols = {c.id: c.kind for c in S.columns_of(db, board)}
    cards = (db.query(Card).filter(Card.board_id == board.id, Card.stage_id == stage.id,
                                   Card.archived == False).order_by(Card.number).all())  # noqa: E712
    left = [c for c in cards if cols.get(c.column_id) != "done"]
    if word == "phase" and left:
        refs = ", ".join(f"{board.key}-{c.number}" for c in left[:6]) + (" and more" if len(left) > 6 else "")
        raise BoardRefused(f"{stage.name} still has {len(left)} card{'s' if len(left) != 1 else ''} open: {refs}. "
                           "Finish them, or move them to a later phase.", 409)
    got = rollup(cards, cols)
    rows = stages_of(db, board)
    after = next((s for s in rows if s.state == "planned"), None)
    if word == "sprint" and left:
        if str(carry or "next").strip().lower() == "backlog":
            after_id = None
        else:
            if after is None:
                after = _new_stage(db, board, "sprint", _next_name(rows), days=sprint_days(board),
                                   position=max(s.position for s in rows) + 1)
                db.flush()
            after_id = after.id
        for c in left:
            c.stage_id = after_id
    stage.state = "done"
    stage.finished_at = utcnow_naive()
    stage.summary = json.dumps({**got, "carried": len(left),
                                "to": after.name if after is not None and left and word == "sprint"
                                and str(carry).lower() != "backlog" else None})
    S.record(db, board, None, "stage_finished", actor, stage=stage.name, kind=word, done=got["done"],
             total=got["total"], carried=len(left))
    db.flush()
    opened = None
    if word == "phase" and after is not None:
        opened = start_stage(db, actor, board.id, after.id)["stage"]
    return {"stage": stage, "next": opened or after, "opened": opened is not None,
            "carried": len(left), "summary": got}


def _next_name(rows: List[Any]) -> str:
    taken = {s.name.lower() for s in rows}
    n = len(rows) + 1
    while f"sprint {n}" in taken:
        n += 1
    return f"Sprint {n}"


# ── epics and the plan that fills one ────────────────────────────────────────

def is_draft(epic) -> bool:
    """Whether the epic's stories are a plan nobody has said yes to yet."""
    if not is_epic(epic) or not epic.proposal:
        return False
    try:
        return bool(json.loads(epic.proposal).get("epic_plan"))
    except (TypeError, ValueError, AttributeError):
        return False


def draft_ids(db, board) -> set:
    from core.database import Card
    return {c.id for c in db.query(Card).filter(Card.board_id == board.id, Card.kind == "epic",
                                                Card.proposal.isnot(None)).all() if is_draft(c)}


def stories_of(db, epic) -> List[Any]:
    from core.database import Card
    return (db.query(Card).filter(Card.parent_id == epic.id, Card.archived == False)  # noqa: E712
            .order_by(Card.number).all())


def _draft_stories(db, epic) -> List[Any]:
    S = _S()
    return [c for c in stories_of(db, epic) if c.source == SOURCE and not c.goal_id
            and S._column_kind(db, c) == "inbox"]


def check_kind(db, card, kind: str) -> None:
    """A card that is part of another, is being worked or has a sprint can't
    become an epic."""
    if kind != "epic" or card.kind == "epic":
        return
    if card.parent_id:
        raise BoardRefused("A card inside another can't be an epic. Take it out first.", 409)
    if card.goal_id:
        raise BoardRefused("Apollo is working this card, so it can't become an epic now.", 409)
    if card.stage_id:
        raise BoardRefused("Take this card out of its sprint or phase first; an epic isn't in one.", 409)
    card.proposal = None        # a lead proposed for a card isn't one for an epic


def check_close(db, card, to_kind: str) -> None:
    """An epic closes when its stories have."""
    S = _S()
    if to_kind != "done" or not is_epic(card):
        return
    still = [c for c in stories_of(db, card) if S._column_kind(db, c) != "done"]
    if still:
        raise BoardRefused(f"{len(still)} of this epic's stories {'is' if len(still) == 1 else 'are'} still "
                           "open. It closes when they are done.", 409)


def story_text(item: Dict[str, Any]) -> Optional[str]:
    """A story in the usual words, from its three parts, above its own text."""
    who = " ".join(str(item.get("as_a") or item.get("who") or "").split())
    want = " ".join(str(item.get("want") or item.get("i_want") or "").split())
    so = " ".join(str(item.get("so_that") or item.get("so") or "").split())
    body = str(item.get("body") or item.get("story") or "").strip()
    if want:
        said = (f"As {who}, " if who else "") + f"I want {want}" + (f", so that {so}" if so else "") + "."
        body = said + ("\n\n" + body if body else "")
    return body or None


def _plan_rate(db, board, actor) -> None:
    from core.database import CardEvent
    since = utcnow_naive() - timedelta(hours=1)
    n = db.query(CardEvent).filter(CardEvent.board_id == board.id, CardEvent.kind == "planned",
                                   CardEvent.actor == actor.name, CardEvent.created_at >= since).count()
    if n >= PLANS_PER_HOUR:
        raise BoardRefused(f"You've filed {n} plans on this board in the last hour, the most an agent may.", 429)


def _story_items(stories: Any) -> List[Dict[str, Any]]:
    if isinstance(stories, str):
        stories = [x.strip(" -*\t") for x in stories.splitlines()]
    if not isinstance(stories, (list, tuple)):
        raise BoardRefused("Stories are a list; each has at least a title.")
    items = [({"title": x} if isinstance(x, str) else x) for x in stories if x]
    if not items or not all(isinstance(x, dict) for x in items):
        raise BoardRefused("Stories are a list; each has at least a title.")
    if len(items) > STORIES_MAX:
        raise BoardRefused(f"An epic's plan is {STORIES_MAX} stories at most. Split it into two epics.")
    return items


def _orders(items: List[Dict[str, Any]]) -> List[List[int]]:
    """For each story, the ones it comes after, as indexes: numbers from 1, or
    titles, in `after`. A circle is refused."""
    titles = {" ".join(str(x.get("title") or "").lower().split()): i for i, x in enumerate(items)}
    out: List[List[int]] = []
    for i, x in enumerate(items):
        want = x.get("after")
        want = [] if want in (None, "") else want if isinstance(want, (list, tuple)) else [want]
        got = []
        for w in want:
            s = " ".join(str(w).lower().split())
            j = int(s) - 1 if s.isdigit() else titles.get(s, -1)
            if not 0 <= j < len(items) or j == i:
                raise BoardRefused(f"Story {i + 1} comes after “{str(w)[:60]}”, which isn't another story in this "
                                   "plan. Use its number, from 1.")
            if j not in got:
                got.append(j)
        out.append(got)
    seen: Dict[int, int] = {}

    def walk(i: int) -> None:
        seen[i] = 1
        for j in out[i]:
            if seen.get(j) == 1:
                raise BoardRefused(f"Stories {j + 1} and {i + 1} each wait on the other. One has to come first.")
            if j not in seen:
                walk(j)
        seen[i] = 2
    for i in range(len(items)):
        if i not in seen:
            walk(i)
    return out


def plan_epic(db, actor, board_id: Any = None, *, card: Any = None, title: Any = None, body: Any = None,
              stories: Any = None, why: Any = None, priority: Any = None) -> Dict[str, Any]:
    """File an epic and its stories, or fill an epic that is there (`card`).
    Each story is `{title, as_a, want, so_that, body, acceptance, points,
    priority, labels, kind, stage, starts, due, after}`; `after` is what it
    waits on. An agent's plan is a draft until a person uses it (`use_plan`),
    and planning the same epic again replaces a draft nobody has used.
    Returns `{"epic", "stories", "left_out", "draft"}`."""
    S = _S()
    items = _story_items(stories)
    after = _orders(items)
    epic = None
    if card:
        epic, board = S.card_for(db, actor, card, need="editor")
        if not is_epic(epic):
            raise BoardRefused(f"{board.key}-{epic.number} isn't an epic. Leave card out and give the epic a "
                               "title to make a new one.", 409)
        if S._column_kind(db, epic) == "done":
            raise BoardRefused("That epic is closed. Reopen it first to add to it.", 409)
    else:
        board = S.board_for(db, actor, board_id, need="editor")
    if actor.is_agent:
        if str(actor.agent).startswith("goal:") and (epic is None or epic.delegate != actor.agent):
            raise BoardRefused("Plan only the epic you were handed.", 403)
        _plan_rate(db, board, actor)
    if epic is None:
        epic = S.add_card(db, actor, board.id, title=title, body=body, kind="epic", priority=priority)
    elif is_draft(epic):
        for old in _draft_stories(db, epic):
            old.archived = True
            S.record(db, board, old, "edited", actor, archived=True)
        db.flush()
    made: List[Any] = [None] * len(items)
    left_out = []
    for i, x in enumerate(items):
        name = x.get("title") or x.get("want")
        dup = S.duplicate_of(db, board, str(name or ""), skip=epic.id)
        if dup is not None:
            left_out.append({"title": dup.title, "ref": f"{board.key}-{dup.number}"})
            made[i] = dup               # what comes after it still waits on it
            continue
        kind = str(x.get("kind") or "story").strip().lower()
        if kind == "epic":
            raise BoardRefused("An epic holds stories, not other epics.")
        stage = x.get("stage") or x.get("sprint") or x.get("phase")
        c = S.add_card(db, actor, board.id, title=name, body=story_text(x), kind=kind,
                       priority=x.get("priority"), labels=x.get("labels"), parent=epic.id,
                       acceptance=x.get("acceptance"), due=x.get("due"), starts=x.get("starts"),
                       points=x.get("points"), stage=_plan_stage(db, board, stage) if stage else None,
                       source=SOURCE, planned=True)
        made[i] = c
    from core.database import CardLink
    for i, before in enumerate(after):
        for j in before:
            a, b = made[j], made[i]
            if a.id != b.id and a not in S.blockers(db, b):
                db.add(CardLink(id=str(uuid.uuid4()), board_id=board.id, owner=board.owner,
                                card_id=a.id, other_id=b.id, kind="blocks"))
                db.flush()
    new = [c for i, c in enumerate(made) if c.source == SOURCE and c.parent_id == epic.id
           and not any(d["ref"] == f"{board.key}-{c.number}" for d in left_out)]
    draft = actor.is_agent
    if draft:
        epic.proposal = json.dumps({"epic_plan": True, "stories": len(new), "by": actor.name,
                                    "why": S._line(why, 400, "Why")})
    S.record(db, board, epic, "planned", actor, stories=len(new))
    db.flush()
    if draft and board.autopilot == "auto":
        use_plan(db, actor, epic.id)
        draft = False
    return {"epic": epic, "board": board, "stories": new, "left_out": left_out, "draft": draft}


def _plan_stage(db, board, which: Any) -> str:
    """The sprint or phase a plan names. A sprint further on that isn't there
    yet is made, so a plan can fill the next three sprints in one call."""
    word = _word(board)
    try:
        found = stage_for(db, board, which)
        if found.state == "done":
            raise BoardRefused(f"{found.name} is finished. Pick one that is running or planned.", 409)
        return found.id
    except BoardRefused as refused:
        if word != "sprint" or refused.status != 404:
            raise
    rows = stages_of(db, board)
    want = " ".join(str(which).split())
    number = want.lower().removeprefix("sprint").strip()
    if not number.isdigit() or not len(rows) < int(number) <= len(rows) + 12:
        raise BoardRefused(f"This board has no sprint called “{want[:60]}”. " + _names(rows), 404)
    for n in range(len(rows) + 1, int(number) + 1):
        last = _new_stage(db, board, "sprint", f"Sprint {n}", days=sprint_days(board),
                          position=max((s.position for s in rows), default=-1) + (n - len(rows)))
    db.flush()
    return last.id


def _epic_for(db, actor, card_id: Any):
    S = _S()
    epic, board = S.card_for(db, actor, card_id, need="editor")
    if not is_draft(epic):
        raise BoardRefused("There's no plan waiting on that card.", 409)
    if actor.is_agent and board.autopilot != "auto":
        raise BoardRefused("Whether to use a plan is the person's call.", 403)
    return epic, board


def use_plan(db, actor, card_id: Any) -> Dict[str, Any]:
    """Say yes to an epic's plan: its stories leave the Inbox, to Ready when
    their sprint or phase is running (or the board is on Flow and Auto), else
    to the Backlog."""
    S = _S()
    epic, board = _epic_for(db, actor, card_id)
    stories = _draft_stories(db, epic)
    epic.proposal = None
    running = active_stage(db, board)
    backlog, ready = S.column_for(db, board, "backlog"), S.column_for(db, board, "ready")
    now_ready = method_of(board) == "flow" and board.autopilot == "auto"
    n = 0
    db.flush()
    for c in stories:
        first = ready if now_ready or (running is not None and c.stage_id == running.id) else backlog
        for col in (first, backlog):
            try:
                S._check_wip(db, col)
            except BoardRefused:
                continue                # full: the story waits a column further back
            c.column_id, c.rank = col.id, S._bottom_rank(db, col)
            c.updated_at = utcnow_naive()
            S.record(db, board, c, "moved", actor, **{"from": "inbox", "to": col.kind, "column": col.name})
            db.flush()
            n += 1
            break
    if S._column_kind(db, epic) == "inbox":
        epic.column_id, epic.rank = backlog.id, S._bottom_rank(db, backlog)
    epic.updated_at = utcnow_naive()
    S.record(db, board, epic, "plan_used", actor, stories=n)
    return {"epic": epic, "board": board, "stories": n}


def drop_plan(db, actor, card_id: Any) -> Dict[str, Any]:
    """Say no: the plan's stories go, the epic stays."""
    S = _S()
    epic, board = _epic_for(db, actor, card_id)
    stories = _draft_stories(db, epic)
    for c in stories:
        c.archived = True
        c.updated_at = utcnow_naive()
    epic.proposal = None
    epic.updated_at = utcnow_naive()
    S.record(db, board, epic, "plan_dropped", actor, stories=len(stories))
    return {"epic": epic, "board": board, "stories": len(stories)}


# ── what Autopilot does with a plan ──────────────────────────────────────────

def roll_sprints(db, board, actor) -> Dict[str, Any]:
    """Auto boards on Agile: a sprint that is over (its last day has passed, or
    everything in it is done) is finished and the next one started, as long as
    that one has cards and its own start date, if it has one, has come. The
    first sprint of a board is a person's to start."""
    from core.database import Card
    out: Dict[str, Any] = {"finished": None, "started": None}
    if method_of(board) != "agile" or board.autopilot != "auto":
        return out
    S = _S()
    now = today()
    running = active_stage(db, board)
    if running is not None:
        cols = {c.id: c.kind for c in S.columns_of(db, board)}
        cards = db.query(Card).filter(Card.board_id == board.id, Card.stage_id == running.id,
                                      Card.archived == False).all()  # noqa: E712
        got = rollup(cards, cols)
        over = bool(running.ends_on and running.ends_on < now)
        if not over and not (got["total"] and got["done"] == got["total"]):
            return out
        finish_stage(db, actor, board.id, running.id)
        out["finished"] = running.id
    rows = stages_of(db, board)
    if not any(s.state == "done" for s in rows):
        return out
    after = next((s for s in rows if s.state == "planned"), None)
    if after is None or (after.starts_on and after.starts_on > now):
        return out
    if not db.query(Card.id).filter(Card.board_id == board.id, Card.stage_id == after.id,
                                    Card.archived == False).first():  # noqa: E712
        return out
    start_stage(db, actor, board.id, after.id)
    out["started"] = after.id
    return out


def waits(db, board) -> List[Dict[str, str]]:
    """What the board's plan waits on a person for: a sprint that is over, or a
    phase whose cards are all done. Nothing on a Flow board."""
    from core.database import Card
    if method_of(board) == "flow":
        return []
    running = active_stage(db, board)
    if running is None or (running.kind == "sprint" and board.autopilot == "auto"):
        return []
    cols = {c.id: c.kind for c in _S().columns_of(db, board)}
    got = rollup(db.query(Card).filter(Card.board_id == board.id, Card.stage_id == running.id,
                                       Card.archived == False).all(), cols)  # noqa: E712
    if got["total"] and got["done"] == got["total"]:
        return [{"stage": running.id, "words": f"Everything in {running.name} is done, so it can be finished."}]
    if running.kind == "sprint" and running.ends_on and running.ends_on < today():
        return [{"stage": running.id, "words": f"{running.name} is over and waits to be finished."}]
    return []


def plans_waiting(db, board) -> int:
    """Epics whose plan waits for a yes and that a goal planned; the ones with
    no goal are counted with the board's other proposals."""
    from core.database import Card
    return sum(1 for c in db.query(Card).filter(Card.board_id == board.id, Card.kind == "epic",
                                                Card.archived == False,  # noqa: E712
                                                Card.proposal.isnot(None), Card.goal_id.isnot(None)).all()
               if is_draft(c))


def context_for(db, board, card) -> str:
    """What a goal is told about where its card sits in the plan."""
    from core.database import BoardStage, Card
    bits = []
    if card.parent_id:
        epic = db.query(Card).filter(Card.id == card.parent_id, Card.kind == "epic").first()
        if epic is not None:
            from src.boards.tool import outside_text
            said = (epic.body or "").strip()[:1200]
            if said and epic.source == "issue":
                said = "\n" + outside_text(said, epic.source_ref)
            bits.append(f"It is part of the epic {board.key}-{epic.number}, {epic.title}."
                        + (f" What the epic is for: {said}" if said else ""))
    if card.stage_id and method_of(board) != "flow":
        stage = db.query(BoardStage).filter(BoardStage.id == card.stage_id).first()
        if stage is not None and stage.kind == STAGE_KIND[method_of(board)]:
            bits.append(f"It is in {stage.name}"
                        + (f", which ends {_ymd(stage.ends_on)}" if stage.state == "active" and stage.ends_on else "")
                        + "." + (f" The {stage.kind}'s goal: {stage.goal.strip()[:600]}" if stage.goal else ""))
    return "\n".join(bits)


# ── dates, for the calendars ─────────────────────────────────────────────────

def dates_for(db, person: str, start: Any, end: Any) -> List[Dict[str, Any]]:
    """What falls between two days on every board the person sees: sprints and
    phases, and cards with a due date that aren't done. Read-only: the board
    is where they change."""
    from core.database import Card
    S = _S()
    first, last = _day(start, "A start"), _day(end, "An end")
    if first is None or last is None or last < first:
        raise BoardRefused("Give a first and a last day, like 2026-12-01 and 2026-12-31.")
    out: List[Dict[str, Any]] = []
    for b in S.boards_for(db, person):
        rows = stages_of(db, b)
        when = schedule(rows)
        for s in rows:
            a, z = when[s.id]
            if z >= first and a <= last:
                out.append({"kind": s.kind, "id": s.id, "board": b.key, "board_id": b.id, "board_name": b.name,
                            "title": f"{b.name}: {s.name}", "from": _ymd(a), "to": _ymd(z), "state": s.state})
        done = {c.id for c in S.columns_of(db, b) if c.kind == "done"}
        for c in (db.query(Card).filter(Card.board_id == b.id, Card.archived == False,  # noqa: E712
                                        Card.due.isnot(None), Card.due >= first).all()):
            a = min(_day(c.starts, "A start") or c.due, c.due)
            if a > last or c.column_id in done:
                continue
            out.append({"kind": "card", "id": c.id, "board": b.key, "board_id": b.id, "board_name": b.name,
                        "ref": f"{b.key}-{c.number}", "title": f"{b.key}-{c.number} {c.title}",
                        "from": _ymd(a), "to": _ymd(c.due), "state": "open"})
    out.sort(key=lambda x: (x["from"], x["board"], x["title"]))
    return out
