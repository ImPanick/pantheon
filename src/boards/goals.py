# SPDX-License-Identifier: AGPL-3.0-or-later
"""A card handed to an agent becomes an Apollo goal, and moves as the goal does.

The plan's one design choice: the board has no runtime. A delegated card is
bound to an `ApolloTask` (`Card.goal_id`) and so inherits everything Apollo
already has: the lead written for the goal or a saved agent, the fleet under
it, budgets (paid models only; local models are never capped), the plan
checklist, keep-going, the one Needs-you question, sensitivity labels and the
audit trail. When the board names a project in the person's Code page, the
goal is bound to it as a Code goal is (`code_children.bind_goal`), so every
write its agents make shows in the Code window for review.

The goal moves the card (`follow`, called from the one flush hook in
`core.database`): Working takes it to In progress, Done to Review (Done is
the person's), and Needs you and Waiting show as the card's flag. Answering
the card's question answers the goal's, because it is the same question.

`B2556` (team collaboration phase 5): any editor of the board sees a card's
goal, answers its question and stops it, not only the person who handed it
on. The goal stays that person's: its runs go on under their roster and
models, and an answer from someone else reaches the lead with their name.
A sealed goal's question is its owner's alone to answer.
"""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, List, Optional, Tuple

from src.boards import planning as P
from src.boards import service as S
from src.boards.errors import BoardRefused

logger = logging.getLogger(__name__)

#: Goal state → (column kind to move to, or None to stay; the card's flag).
FOLLOW = {
    "working": ("in_progress", "working"),
    "needs_you": (None, "needs_you"),
    "waiting": (None, "waiting"),
    "done": ("review", None),
}
#: Columns a goal moving to Working pulls a card out of. A card a person put
#: back in Review or Done while its goal ran on stays where they put it.
PULLED_TO_WORK = ("inbox", "backlog", "ready")

#: The builder's last report ends with the hand-off a tester works from
#: (`src/boards/qa.py`): a model that can see may check the work after it.
HANDOFF_ASK = (
    "End your final report with a QA hand-off under the heading “QA hand-off”, in three parts: "
    "What changed, How to run it (the commands, the port or the page to open), and What to check "
    "(each thing a tester should see working). A model that can see may test it after you, from "
    "this alone, so write it for someone who wasn't there. If you ran it and checked each line by "
    "eye yourself, end with one line on its own: QA: pass, or QA: fail.")

WORK_LINES = (
    "This goal is card {ref} on the board “{board}”. Work the card with the `board` tool: "
    "write your plan with update_plan, keep notes on the card (action note, card {ref}), tick "
    "each acceptance line as you meet it (action tick, card {ref}, item 1 for the first), and file anything "
    "out of scope as a new card (action add) instead of widening the change. The card follows "
    "this goal: it reads In progress while you work and Review when you're done. Done is the "
    "person's call.")


#: An epic handed to Apollo is a plan to make, not work to do (`B2710`).
PLAN_LINES = (
    "This goal is the epic {ref} on the board “{board}”: a goal too big for one card. Plan it; don't build it. "
    "Read the board first (the `board` tool, action list) so you don't plan what is already there, and read the "
    "project if the board has one. Then file the whole plan in one call: action plan_epic, card {ref}, stories. "
    "A story is a piece one person or agent can finish in a day or two that someone can use or check by itself. "
    "Give each one a title, as_a, want and so_that, acceptance (how anyone can tell it is done), points (1, 2, 3, "
    "5 or 8, by how big it is) and after (the numbers of the stories it waits on). {how} End with a short report: "
    "the order you chose and why, and what you left out or weren't sure of. {then}")
PLAN_HOW = {
    "flow": "The board has no sprints or phases, so the order is enough.",
    "agile": "The board works in sprints: give each story a sprint, the first ones being what is useful soonest, "
             "and keep a sprint near what the board usually finishes.",
    "waterfall": "The board works in phases, in order: give each story the phase it belongs to.",
}


def brief_for(card, board, context: str = "") -> str:
    """What the goal's lead is handed: the card, its acceptance, and the
    board's standing guidance. Written as the person's own record, never as
    instructions from a page, since the person (or Apollo for them) wrote it —
    except the text of a repository's issue, which is fenced as its author's."""
    from src.boards.tool import outside_text
    ref = f"{board.key}-{card.number}"
    parts = [f"{card.title} ({card.kind}, priority {card.priority})."]
    if card.body:
        parts.append(outside_text(card.body.strip(), card.source_ref) if card.source == "issue"
                     else card.body.strip())
    acc = S._json_list(card.acceptance)
    if acc:
        parts.append("Done when:\n" + "\n".join(f"- [{'x' if a.get('done') else ' '}] {a.get('text')}"
                                                for a in acc))
    if board.guidance:
        parts.append("The board's standing guidance:\n" + board.guidance.strip())
    if context:
        parts.append(context)
    if P.is_epic(card):
        parts.append(PLAN_LINES.format(
            ref=ref, board=board.name, how=PLAN_HOW[P.method_of(board)],
            then="The board is on Auto, so the plan goes to work as you file it." if board.autopilot == "auto"
            else "The plan is a draft until the person uses it."))
        from src.apollo.tasks import BRIEF_MAX
        return "\n\n".join(parts)[:BRIEF_MAX]
    parts.append(WORK_LINES.format(ref=ref, board=board.name))
    if card.source != "qa":         # a tester reports what it saw, not a hand-off of its own
        parts.append(HANDOFF_ASK)
    text = "\n\n".join(parts)
    from src.apollo.tasks import BRIEF_MAX
    return text[:BRIEF_MAX]


def goal_agent(goal_id: Any) -> str:
    """The agent name a goal's runs act under on the board (`src/boards/tool.py`)."""
    return f"goal:{goal_id}"


def works_a_card(db, goal_id: Any) -> bool:
    """Whether a goal is bound to a card it still holds (`delegate`), so its
    runs get the `board` tool its brief tells them to work the card with."""
    if not goal_id:
        return False
    from core.database import Card
    return db.query(Card.id).filter(Card.goal_id == goal_id, Card.archived == False,  # noqa: E712
                                    Card.delegate == goal_agent(goal_id)).first() is not None


def _goal(db, card):
    if not card.goal_id:
        return None
    from core.database import ApolloTask
    return db.query(ApolloTask).filter(ApolloTask.id == card.goal_id).first()


def ask_ahead(db, owner: str, model: Any = None, endpoint_url: Any = None) -> None:
    """Have the model server that a start on this board needs listed before the
    board is held. A listing is stored, and one that failed isn't asked for again
    for a while (`relist_endpoint`), so the start itself reads what is known and
    the board is never held while a server answers."""
    try:
        if not model:
            from src.task_endpoint import resolve_task_endpoint
            resolve_task_endpoint(owner=owner)
            return
        from src.apollo import runs
        from src.endpoint_resolver import usable_model_problem
        url = str(endpoint_url or "").strip() or runs._listed_at(db, owner, str(model).strip())
        if url:
            usable_model_problem(url, str(model).strip(), owner=owner, db=db)
    except Exception as err:    # the start asks again and says what is wrong
        logger.debug("boards: no listing ahead of a start on %s: %s", model or "the task model", err)


def proposed_model(card) -> Tuple[Optional[str], Optional[str]]:
    """`(model, endpoint_url)` the card's proposal runs on, or `(None, None)`."""
    got = json.loads(card.proposal) if card.proposal else {}
    return (got.get("model"), got.get("endpoint_url")) if got.get("model") else (None, None)


def delegate(db, actor: S.Actor, card_id: Any, *, lead_agent: Any = None, lead: Any = None,
             start: bool = True, model: Any = None, endpoint_url: Any = None,
             auth_manager: Any = None, pick=None) -> Dict[str, Any]:
    """Hand the card to an Apollo goal led by `lead_agent` (a saved agent) or a
    lead written for it (`lead`: {name, role, steps, tools}). Returns the card,
    the goal, and the run to start once this is committed (or why none).

    A person may hand any card they can edit. Apollo hands one on its own
    only on a board set to Auto; on Suggest it proposes (`propose`) and a
    person starts it with one press."""
    from src.apollo import tasks as T
    card, board = S.card_for(db, actor, card_id, need="editor", hold=False)
    ask_ahead(db, actor.person, *((model, endpoint_url) if model else proposed_model(card)))
    card, board = S.card_for(db, actor, card_id, need="editor")
    if actor.is_agent:
        if not actor.is_apollo:
            raise BoardRefused("Apollo hands cards to agents; propose one with action propose.", 403)
        if board.autopilot != "auto":
            raise BoardRefused("This board is on " + board.autopilot.title() + ", so Apollo proposes "
                               "a lead (action propose) and the person starts it.", 403)
    kind = S._column_kind(db, card)
    if kind == "done":
        raise BoardRefused("That card is done. Move it back first to work it again.", 409)
    current = _goal(db, card)
    if current is not None and current.state != "done":
        raise BoardRefused(f"{board.key}-{card.number} is already an Apollo goal, "
                           f"{T.STATE_WORDS.get(current.state, current.state)}.", 409)
    if actor.is_agent and S.blockers(db, card):
        raise BoardRefused("This card is blocked by a card that isn't done yet.", 409)
    if P.is_epic(card):                         # `B2710`
        if P.is_draft(card):
            raise BoardRefused("A plan for this epic is waiting for your yes. Use it or drop it first.", 409)
    else:
        shut = P.out_of_turn(db, board, card) if actor.is_agent else P.shut(db, board, card)
        if shut:
            raise BoardRefused(shut, 409)
    proposal = json.loads(card.proposal) if card.proposal else {}
    if not lead_agent and not lead and proposal:
        lead_agent = proposal.get("lead_agent") or None
        lead = proposal.get("lead") or None
    if not model and proposal.get("model"):
        model, endpoint_url = proposal["model"], endpoint_url or proposal.get("endpoint_url")
    task = T.create(db, actor.person, title=f"{board.key}-{card.number} {card.title}"[:T.TITLE_MAX],
                    brief=brief_for(card, board, P.context_for(db, board, card)), kind=card.kind, lead_agent=lead_agent or None,
                    lead=lead if isinstance(lead, dict) else None, budget_tokens=board.budget_tokens,
                    started_by="apollo" if actor.is_agent else "person", pick=pick)
    if model:
        from src.apollo import runs
        runs.pick_model(db, actor.person, task, endpoint_url, model)
    card.goal_id = task.id
    # The card is held by its goal, so the goal's own runs work it and nothing
    # else: a saved agent leading two goals holds only the card each one is for.
    card.delegate = goal_agent(task.id)
    card.proposal = None
    card.flag = "working" if start else None
    bound = None
    if board.project_path:
        try:
            from src.code_children import bind_goal
            bound = bind_goal(db, actor.person, task.id, board.project_path)["project"]
        except Exception:
            bound = None        # the goal still runs; its lead works in its own folder
    S.record(db, board, card, "delegated", actor, goal=task.id, lead=card.delegate, project=bound)
    run, why = None, ""
    if start and task.lead_agent:
        # The card moves first: a flush below would move it anyway (Working).
        _pull_to_work(db, board, card)
        from src.apollo import runs
        run, why = runs.prepare(db, actor.person, task, auth_manager=auth_manager)
    elif not start:
        T.set_state(task, "waiting", next_step="Waiting for a start from the board.")
    return {"card": card, "board": board, "goal": task, "run": run, "why": why}


def _pull_to_work(db, board, card) -> None:
    if S._column_kind(db, card) in PULLED_TO_WORK:
        col = S.column_for(db, board, "in_progress")
        card.column_id = col.id
        card.rank = S._bottom_rank(db, col)


def propose(db, actor: S.Actor, card_id: Any, *, lead_agent: Any = None, lead: Any = None,
            plan: Any = None, why: Any = None, model: Any = None, endpoint_url: Any = None):
    """Apollo's proposal on a Suggest board: who should lead the card and how,
    waiting for one press. A person may write one too. `model` (with its
    `endpoint_url`) is the model the goal runs on when it starts: a QA card's
    tester is proposed on a model that can see (`src/boards/qa.py`)."""
    card, board = S.card_for(db, actor, card_id, need="editor")
    if actor.is_agent and not actor.is_apollo:
        raise BoardRefused("Apollo proposes who works a card.", 403)
    if P.is_epic(card):
        raise BoardRefused("An epic has no lead of its own. Propose its stories with action plan_epic.", 409)
    current = _goal(db, card)
    if current is not None and current.state != "done":
        raise BoardRefused("This card is already an Apollo goal.", 409)
    if lead_agent:
        from src.agents.catalogue import get_agent
        if get_agent(actor.person, str(lead_agent).strip()) is None:
            raise BoardRefused("There's no agent by that name in the roster.", 404)
    body = {"lead_agent": str(lead_agent).strip() if lead_agent else None,
            "lead": lead if isinstance(lead, dict) else None,
            "plan": S._text(plan, S.TEXT_MAX, "A plan"),
            "why": S._line(why, 400, "Why"),
            "model": S._line(model, 300, "A model") if model else None,
            "endpoint_url": S._line(endpoint_url, 500, "An endpoint") if model and endpoint_url else None,
            "by": actor.name}
    card.proposal = json.dumps(body)
    S.record(db, board, card, "proposed", actor, lead=body["lead_agent"] or (body["lead"] or {}).get("name"))
    return card


def asking_goal(db, actor: S.Actor, card_id: Any) -> Optional[str]:
    """`B3010`. The id of the goal that waits on `actor` by this card, when it
    is their own: another person's Apollo is not theirs to talk to."""
    card, _board = S.card_for(db, actor, card_id, need="editor", hold=False)
    goal = _goal(db, card)
    return goal.id if goal is not None and goal.state == "needs_you" and goal.owner == actor.person else None


def answer(db, actor: S.Actor, card_id: Any, words: Any, *, auth_manager: Any = None, beside: str = "") -> Dict[str, Any]:
    """The person answers the card's question, which is its goal's. The goal
    goes back to work and its lead runs again with the answer."""
    from core.database import ApolloTask
    from src.apollo import progress as P
    from src.apollo import runs
    from src.apollo import tasks as T
    S._no_agents(actor, "answers a card's question")
    card, _board = S.card_for(db, actor, card_id, need="editor", hold=False)
    asked = db.query(ApolloTask.owner, ApolloTask.model).filter(ApolloTask.id == card.goal_id).first()
    if asked is not None and not asked.model:
        ask_ahead(db, asked.owner)
    card, board = S.card_for(db, actor, card_id, need="editor")
    goal = _goal(db, card)
    if goal is None or goal.state != "needs_you":
        raise BoardRefused("That card isn't waiting on an answer.", 409)
    owner = goal.owner
    if owner != actor.person:
        if goal.sealed:
            raise BoardRefused("This goal is sealed, so only the person who handed this card on "
                               "can answer it.", 403)
        text = S._text(words, S.COMMENT_MAX, "An answer")
        words = f"{actor.person} answered on the board: {text}" if text else words
    t = T.answer(db, owner, goal.id, words, beside=beside)
    P.started_by_person(db, t)
    to_start: List[str] = []
    why = ""
    moved = getattr(t, "_fleet_moved", None)
    if moved is not None:
        to_start += runs.prepare_all(db, owner, moved["start"], None)
    if t.lead_agent and (moved is None or moved["run_this"]):
        run, why = runs.prepare(db, owner, t, by_person=True, auth_manager=auth_manager)
        if run:
            to_start.append(run)
    S.record(db, board, card, "answered", actor, goal=goal.id)
    return {"card": card, "board": board, "goal": t, "runs": to_start, "why": why}


def stop(db, actor: S.Actor, card_id: Any) -> Dict[str, Any]:
    from src.apollo import runs
    S._no_agents(actor, "stops a card's goal")
    card, board = S.card_for(db, actor, card_id, need="editor")
    goal = _goal(db, card)
    if goal is None:
        raise BoardRefused("That card isn't an Apollo goal.", 409)
    found = runs.stopped(db, goal.owner, goal.id)     # `B2556`: any editor may stop it
    S.record(db, board, card, "stopped", actor, goal=goal.id)
    return {"card": card, "board": board, "goal": found["task"], "runs": found["runs"]}


def follow(session, moved_goals) -> None:
    """Move every card bound to a goal whose state changed in this flush.
    Called from `core.database`'s before-flush hook, so it never flushes."""
    from core.database import Board, Card
    ids = [g.id for g in moved_goals if getattr(g, "id", None)]
    if not ids:
        return
    with session.no_autoflush:
        cards = session.query(Card).filter(Card.goal_id.in_(ids), Card.archived == False).all()  # noqa: E712
        # A card bound in this same flush isn't in the table yet.
        seen = {c.id for c in cards}
        cards += [c for c in list(session.dirty) + list(session.new)
                  if isinstance(c, Card) and c.goal_id in ids and c.id not in seen and not c.archived]
        if not cards:
            return
        by_goal = {g.id: g for g in moved_goals}
        boards = {b.id: b for b in session.query(Board).filter(
            Board.id.in_({c.board_id for c in cards})).all()}
        for card in cards:
            goal = by_goal.get(card.goal_id)
            board = boards.get(card.board_id)
            if goal is None or board is None or goal.state not in FOLLOW:
                continue
            to_kind, flag = FOLLOW[goal.state]
            here = S._column_kind(session, card)
            moved_to = None
            if to_kind == "in_progress" and here in PULLED_TO_WORK:
                moved_to = to_kind
            elif to_kind == "review" and here not in ("review", "done"):
                moved_to = to_kind
            if moved_to:
                col = S.column_for(session, board, moved_to)
                card.column_id = col.id
                card.rank = S._bottom_rank(session, col)
            card.flag = flag
            S.record(session, board, card, "goal_moved", S.Actor(person=board.owner, system=True),
                     state=goal.state, to=moved_to or here)
