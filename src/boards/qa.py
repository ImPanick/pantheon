# SPDX-License-Identifier: AGPL-3.0-or-later
"""QA by eye goes to a model that can see (`B2465`, Boards phase five).

The owner's direction, 2026-12-10: "When a software enters a QA state, it
should be verified what limitations the LLM has (if no visual based
training.. it should annotate that) - which would then pass the task (QA
Testing) back to Apollo to select a model with vision to be able to run the
application/software in conjunction with hand-off from the LLM that built it
(can be done via docs, and preferred this way due to the limitations on some
machines - we don't want to overload the machine)".

A card's QA state is its Review column, where its goal puts it when the goal
is done (`goals.FOLLOW`). Then, once per goal:

- **Limits.** Pantheon asks the builder's own endpoint whether the model that
  built the card can see (`chat_helpers.vision_answer`: LM Studio, Ollama,
  OpenRouter and llama.cpp say so; the name list otherwise) and notes the
  answer on the card. It is Pantheon's check, never the model's word about
  itself. Unknown counts as can't see: a check by eye needs a model that can.
- **Hand-off.** The builder ends its report with a QA hand-off (what changed,
  how to run it, what to check; `goals.WORK_LINES`). Pantheon keeps it on the
  card as a document, so the tester reads it after the builder has finished
  and nothing runs two models side by side: the builder's model can be
  unloaded before the tester's loads, which the shared model loading gate in
  `llm_core` decides from the machine's memory.
- **The tester.** When the builder can't see, a QA sub-card is filed in Ready
  with the hand-off as its brief, a lead written to run the software in the
  workstation and check it by eye, and the vision model from Settings →
  Vision (then its fallbacks) picked for its goal. On Auto the pulse starts it
  like any Ready card; on Suggest it waits for one press; on Off only the note
  is written, and a person hands QA on from the card (`hand`).

Everything here acts as Pantheon or as the person who pressed, through the
same calls a press makes, so the board's rules (WIP limits, roles, budgets
on paid models only) hold either way round.
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

from src.boards import service as S
from src.boards.errors import BoardRefused

logger = logging.getLogger(__name__)

#: A QA card's source, so its own goal finishing doesn't ask for QA again.
SOURCE = "qa"
LABEL = "qa"
LIMITS_EVENT = "qa_limits"
HANDED_EVENT = "qa_handed"
HANDOFF_MAX = 6000
#: Cards checked on one board in one pulse; the rest wait for the next.
CHECKS_PER_PULSE = 5

_HEAD = re.compile(r"^[ \t>#*_-]*QA[ \t]+hand[- ]?off\b[^\n]*$", re.IGNORECASE | re.MULTILINE)
#: The verdict line a tester (or a builder Pantheon found can see) ends with.
_VERDICT = re.compile(r"^[ \t>#*_-]*QA(?:[ \t]+verdict)?[ \t*_]*[:\u2013\u2014-][ \t*_]*(pass(?:ed)?|fail(?:ed)?)\b",
                      re.IGNORECASE | re.MULTILINE)

QA_LEAD = {
    "name": "QA tester",
    "role": "Runs what was built and checks it by eye against the builder's hand-off.",
    "steps": [
        "Read the hand-off in this goal's brief: what changed, how to run it, what to check.",
        "Start the software the way the hand-off says, in the workstation, and look at it with the "
        "computer tool's screenshots.",
        "Check each line under What to check by eye, and write what you saw for each, pass or fail.",
        "Change no code: file anything broken as a new card with what you saw and how to see it again.",
        "Stop what you started when you're done, so the machine has its memory back.",
        "Report pass or fail for each check, then end with one line on its own: QA: pass when "
        "every check passed, or QA: fail.",
    ],
    "tools": ["read_file", "ls", "grep", "glob", "bash", "computer", "update_plan", "use_skill"],
}


# ── the builder's limits ─────────────────────────────────────────────────────

def _short(model: str) -> str:
    return str(model or "").rstrip("/").split("/")[-1] or "the model"


def limits(db, owner: str, goal) -> Dict[str, Any]:
    """What Pantheon can tell about the model that built the card:
    `{"model", "endpoint_url", "sees": True | False | None, "words"}`."""
    from src.apollo import runs
    url, model, _picked = runs.goal_model(db, owner, goal)
    if not model:
        return {"model": None, "endpoint_url": None, "sees": None,
                "words": "Pantheon couldn't tell which model built this, so QA by eye goes "
                         "to a model that can see."}
    sees: Optional[bool] = None
    try:
        from src.chat_helpers import vision_answer
        sees = vision_answer(model, url or "")
    except Exception as err:    # an endpoint that can't be asked says nothing either way
        logger.debug("board qa: no vision answer for %s: %s", model, err)
    name = _short(model)
    if sees is True:
        words = f"Built on {name}, which can see screens, so it could check its own work by eye."
    elif sees is False:
        words = (f"Built on {name}, which can't see screens (its endpoint takes text only). "
                 "QA by eye goes to a model that can see.")
    else:
        words = (f"Built on {name}. Nothing says it can see screens, so QA by eye goes to a "
                 "model that can.")
    return {"model": model, "endpoint_url": url or None, "sees": sees, "words": words}


# ── the hand-off ─────────────────────────────────────────────────────────────

def _final_report(db, goal) -> str:
    """The answer the goal's last run left (`agents.runtime.record_report`)."""
    from core.database import AgentRunReport
    from src.apollo import progress as P
    run_id = P.landed_run(db, goal)
    row = db.get(AgentRunReport, run_id) if run_id else None
    if row is None:
        return ""
    try:
        answer = json.loads(row.report or "{}").get("answer")
    except (TypeError, ValueError):
        return ""
    return str(answer or "").strip()


def handoff_from(report: str) -> str:
    """The QA hand-off part of a report, from its heading on; the whole
    report when it has none (a model that left the heading off still wrote
    what it did)."""
    text = str(report or "").strip()
    found = _HEAD.search(text)
    if found:
        text = text[found.start():].strip()
    return text[:HANDOFF_MAX]


def handoff(db, card, board, goal) -> str:
    """The document the tester works from: the builder's own hand-off (or its
    report), the card's acceptance as what to check when the builder wrote
    none, and where the project is."""
    parts: List[str] = []
    got = handoff_from(_final_report(db, goal))
    if not got and goal is not None and getattr(goal, "outcome", None):
        got = str(goal.outcome).strip()
    parts.append(got or "The builder left no hand-off. Work from the card and its acceptance.")
    acc = S._json_list(card.acceptance)
    if acc and "what to check" not in got.lower():
        parts.append("What to check (the card's acceptance):\n"
                     + "\n".join(f"- {a.get('text')}" for a in acc if a.get("text")))
    if board.project_path:
        parts.append(f"The project: {board.project_path}")
    return "\n\n".join(parts)[:S.BODY_MAX]


# ── the tester's model ───────────────────────────────────────────────────────

def vision_pick(db, owner: str) -> Tuple[Optional[str], Optional[str], str]:
    """`(endpoint_url, model, "")` for the first model that can see and is
    listed now: Settings → Vision's model, then its fallbacks. With none,
    `(None, None, why)`."""
    try:
        from src.settings import load_settings
        settings = load_settings() or {}
    except Exception:
        settings = {}
    if not settings.get("vision_enabled", True):
        return None, None, "Vision is switched off in Settings → Vision, so no model can test by eye."
    found: List[Tuple[str, str]] = []
    try:
        from src.document_processor import _resolve_vl_model
        url, model, _headers = _resolve_vl_model(settings.get("vision_model", "") or "", owner=owner)
        found.append((url, model))
    except Exception:
        pass                        # none set and none found: the fallbacks may still have one
    try:
        from src.endpoint_resolver import resolve_vision_fallback_candidates
        found += [(c[0], c[1]) for c in resolve_vision_fallback_candidates(owner=owner) if c]
    except Exception:
        pass                        # no fallbacks to read: Settings → Vision's own model still counts
    from src.chat_helpers import vision_answer
    from src.endpoint_resolver import usable_model_problem
    for url, model in found:
        if not url or not model:
            continue
        try:
            if vision_answer(model, url) is False:
                continue            # its own endpoint says it can't see
            if usable_model_problem(url, model, owner=owner, db=db):
                continue            # not listed now
        except Exception as err:
            logger.debug("board qa: %s can't be checked: %s", model, err)
            continue
        return url, model, ""
    return None, None, ("No model that can see is set up for QA. Set one in Settings → Vision, "
                        "then press Hand QA on the card.")


# ── the card ─────────────────────────────────────────────────────────────────

def _events(db, card, kind: str) -> List[Dict[str, Any]]:
    from core.database import CardEvent
    rows = (db.query(CardEvent).filter(CardEvent.card_id == card.id, CardEvent.kind == kind)
            .order_by(CardEvent.seq).all())
    out = []
    for r in rows:
        try:
            out.append(json.loads(r.data) if r.data else {})
        except (TypeError, ValueError):
            out.append({})
    return out


def noted(db, card) -> Optional[Dict[str, Any]]:
    """The latest limits note on the card for its current goal, or None."""
    for data in reversed(_events(db, card, LIMITS_EVENT)):
        if data.get("goal") == card.goal_id:
            return data
    return None


def _goal(db, card):
    from src.boards.goals import _goal as goal_of
    return goal_of(db, card)


def open_qa_card(db, card):
    """The QA sub-card already filed for this card and not done, or None."""
    from core.database import Card
    for sub in (db.query(Card).filter(Card.parent_id == card.id, Card.archived == False,  # noqa: E712
                                      Card.source == SOURCE).all()):
        if S._column_kind(db, sub) != "done":
            return sub
    return None


def due(db, board) -> List[Any]:
    """Review cards whose goal is done and whose builder hasn't been checked
    for this goal. A QA card's own goal finishing asks for nothing more. An
    issue's card a person moved on to Done first is checked too, since its
    issue closes only once QA passes (`issues.close_done`)."""
    from core.database import Card
    cols = {c.id: c.kind for c in S.columns_of(db, board) if c.kind in ("review", "done")}
    if "review" not in cols.values():
        return []
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.column_id.in_(list(cols)), Card.goal_id.isnot(None))
            .order_by(Card.rank, Card.number).all())
    out = []
    for card in rows:
        if card.source == SOURCE or card.kind == "epic":      # an epic's goal wrote a plan, not work to test
            continue
        if cols.get(card.column_id) == "done" and card.source != "issue":
            continue
        goal = _goal(db, card)
        if goal is None or goal.state != "done" or noted(db, card) is not None:
            continue
        out.append(card)
    return out


def check(db, board, card, seen: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Note the builder's limits and keep its hand-off on the card, once per
    goal. Answers the note's data. `seen` is what `limits` said, for a caller
    that asked before it took the board."""
    goal = _goal(db, card)
    if goal is None:
        raise BoardRefused("That card has no goal, so there's no builder to check.", 409)
    seen = seen or limits(db, board.owner, goal)
    doc = handoff(db, card, board, goal)
    data = {"goal": goal.id, "model": seen["model"], "sees": seen["sees"], "words": seen["words"],
            "handoff": doc}
    S.record(db, board, card, LIMITS_EVENT, S.Actor(person=board.owner, system=True), **data)
    return data


def room_line(url: str, model: str) -> str:
    """The one sentence `model_swap` passes on when the tester can only load
    once the builder (or another model) is unloaded; empty when it fits, is a
    cloud model, or the server can't be read. Nothing is unloaded here: that
    happens at the local-model gate when the QA goal's first call runs."""
    try:
        from src import model_swap
        return (model_swap.plan(url, model) or {}).get("say") or ""
    except Exception:
        logger.debug("model_swap.plan failed for the QA hand-off", exc_info=True)
        return ""


def _handed(db, card) -> Dict[str, Any]:
    """The latest hand-off of this card's current goal to a tester, or {}."""
    for data in reversed(_events(db, card, HANDED_EVENT)):
        if data.get("goal") == card.goal_id:
            return data
    return {}


def view(db, card) -> Optional[Dict[str, Any]]:
    """What the card's drawer shows of QA, or None before its goal is done."""
    got = noted(db, card)
    if got is None:
        return None
    qa_card = open_qa_card(db, card)
    ref = None
    if qa_card is not None:
        from core.database import Board
        board = db.query(Board).filter(Board.id == card.board_id).first()
        ref = f"{board.key}-{qa_card.number}" if board is not None else None
    return {"sees": got.get("sees"), "model": got.get("model"), "words": got.get("words"),
            "handoff": got.get("handoff") or "",
            "qa_card": {"id": qa_card.id, "ref": ref, "title": qa_card.title} if qa_card else None,
            "can_hand": got.get("sees") is not True and qa_card is None,
            "room": _handed(db, card).get("room") or "" if qa_card is not None else ""}


@dataclass
class Ahead:
    """What the model servers said about one card's QA, asked before the board
    is held: the goal it is about, its builder's limits (None when they are on
    the card already) and the tester (None when nobody needs one)."""
    goal: Any
    seen: Optional[Dict[str, Any]] = None
    pick: Optional[Tuple[Optional[str], Optional[str], str]] = None
    room: str = ""


def _ask_ahead(db, board, card, *, tester: bool) -> Ahead:
    out = Ahead(card.goal_id)
    got = noted(db, card)
    if got is None:
        got = out.seen = limits(db, board.owner, _goal(db, card))
    if tester or (got["sees"] is not True and board.autopilot in ("suggest", "auto")):
        out.pick = vision_pick(db, board.owner)
        if out.pick[1]:
            out.room = room_line(out.pick[0], out.pick[1])
    return out


def look_ahead(db, board) -> Dict[str, Ahead]:
    """What the pulse's QA round needs from the model servers, by card."""
    return {card.id: _ask_ahead(db, board, card, tester=False)
            for card in due(db, board)[:CHECKS_PER_PULSE]}


def _may_hand(db, actor: S.Actor, card, board) -> Optional[Dict[str, Any]]:
    """Refuse a hand-off that can't be made; else the card's limits note, or
    None when its builder is still to be checked."""
    if actor.is_agent and not actor.is_apollo:
        raise BoardRefused("Apollo hands QA to a tester; say so on the card instead.", 403)
    if card.source == SOURCE:
        raise BoardRefused("This is a QA card already.", 409)
    have = open_qa_card(db, card)
    if have is not None:
        raise BoardRefused(f"{board.key}-{have.number} is already testing this card.", 409)
    got = noted(db, card)
    if got is None and not (card.goal_id and getattr(_goal(db, card), "state", None) == "done"):
        raise BoardRefused("QA starts once the card's goal is done and the card is in Review.", 409)
    return got


def hand(db, actor: S.Actor, card_id: Any, ahead: Optional[Ahead] = None) -> Dict[str, Any]:
    """File the QA sub-card for a model that can see, with the hand-off as
    its brief and the vision model picked for its goal. It lands in Ready
    (Backlog when Ready is full) with the lead proposed, so a board on Auto
    starts it in its next round and a person starts it with one press.
    Answers `{"card", "qa_card", "model", "why"}`; `qa_card` is None and
    `why` says so when no model that can see is set up.

    The model servers are asked first (or were: `ahead`), then the board is
    held and the card read again, so nobody waits on a server for the board."""
    if ahead is None:
        card, board = S.card_for(db, actor, card_id, need="editor", hold=False)
        _may_hand(db, actor, card, board)
        ahead = _ask_ahead(db, board, card, tester=True)
    card, board = S.card_for(db, actor, card_id, need="editor")
    if card.goal_id != ahead.goal:
        raise BoardRefused("This card was handed on again just now. Look at it again.", 409)
    got = _may_hand(db, actor, card, board) or check(db, board, card, ahead.seen)
    url, model, why = ahead.pick
    if not model:
        S.record(db, board, card, HANDED_EVENT, actor, goal=got.get("goal"), model=None, words=why)
        return {"card": card, "qa_card": None, "model": None, "why": why}
    room = ahead.room
    body = got.get("handoff") or ""
    if room:
        body = f"{body}\n\nBefore the tester loads: {room}".strip()
    system = S.Actor(person=board.owner, system=True)
    fields = dict(title=f"QA: {card.title}"[:S.TITLE_MAX], body=body,
                  kind="task", priority=card.priority, labels=[LABEL], parent=card.id,
                  acceptance=[{"text": "Every line under What to check passes by eye"}], source=SOURCE)
    try:
        with db.begin_nested():
            qa_card = S.add_card(db, system, board.id, column="ready", **fields)
    except BoardRefused:
        qa_card = S.add_card(db, system, board.id, column="backlog", **fields)
    from src.boards import goals as G
    G.propose(db, system, qa_card.id, lead=QA_LEAD, model=model, endpoint_url=url,
              why=f"{_short(model)} can see, so it runs the build and checks it by eye."
                  + (f" {room}" if room else ""))
    S.record(db, board, card, HANDED_EVENT, actor, goal=got.get("goal"), model=model,
             qa=f"{board.key}-{qa_card.number}", room=room)
    return {"card": card, "qa_card": qa_card, "model": model, "why": ""}


# ── the verdict ──────────────────────────────────────────────────────────────

def verdict_of(report: Any) -> Optional[str]:
    """"pass" or "fail" from a report's last QA verdict line, or None."""
    found = _VERDICT.findall(str(report or ""))
    if not found:
        return None
    return "pass" if found[-1].lower().startswith("pass") else "fail"


def _latest_qa_card(db, card):
    from core.database import Card
    return (db.query(Card).filter(Card.parent_id == card.id, Card.archived == False,  # noqa: E712
                                  Card.source == SOURCE)
            .order_by(Card.number.desc()).first())


def result(db, card) -> Dict[str, Any]:
    """Whether the card's work passed QA, from the latest QA card's report;
    with none, from the builder's own report when Pantheon found it can see
    (`check`). Never from a builder that can't see, whatever it says.
    Answers `{"verdict": "pass"|"fail"|None, "by", "ref", "report", "why"}`."""
    from core.database import Board
    board = db.query(Board).filter(Board.id == card.board_id).first()
    key = board.key if board is not None else "?"
    sub = _latest_qa_card(db, card)
    if sub is not None:
        ref = f"{key}-{sub.number}"
        goal = _goal(db, sub)
        if goal is None or goal.state != "done":
            return {"verdict": None, "by": None, "ref": ref, "report": "",
                    "why": f"QA ({ref}) hasn't finished."}
        report = _final_report(db, goal)
        got = verdict_of(report)
        model = _handed(db, card).get("model")
        why = {"pass": "", "fail": f"QA ({ref}) failed."}.get(
            got, f"QA ({ref}) finished without a pass or fail line.")
        return {"verdict": got, "by": model, "ref": ref, "report": report, "why": why}
    note = noted(db, card)
    if note is not None and note.get("sees") is True:
        goal = _goal(db, card)
        report = _final_report(db, goal) if goal is not None and goal.state == "done" else ""
        got = verdict_of(report)
        why = {"pass": "", "fail": "The builder's own check failed."}.get(
            got, "The builder can see but didn't say whether its own check passed.")
        return {"verdict": got, "by": note.get("model"), "ref": None, "report": report, "why": why}
    return {"verdict": None, "by": None, "ref": None, "report": "", "why": "QA hasn't run on this card."}


def pass_board(db, board, seen: Dict[str, Ahead]) -> Dict[str, List[str]]:
    """The pulse's QA round on one board: note each finished card's builder,
    and on Suggest and Auto boards hand QA on when the builder can't see.
    `seen` is `look_ahead`'s answer; a card that came due since waits for the
    next round."""
    out: Dict[str, List[str]] = {"checked": [], "handed": []}
    if not seen:
        return out
    S._hold(db, board)
    for card in due(db, board):
        ahead = seen.get(card.id)
        if ahead is None or ahead.goal != card.goal_id:
            continue
        got = check(db, board, card, ahead.seen)
        out["checked"].append(card.id)
        if ahead.pick is None or board.autopilot not in ("suggest", "auto"):
            continue
        try:
            with db.begin_nested():
                done = hand(db, S.Actor(person=board.owner, agent="apollo"), card.id, ahead)
        except BoardRefused as refused:
            logger.info("board qa: %s-%s not handed on: %s", board.key, card.number, refused)
            continue
        if done["qa_card"] is not None:
            out["handed"].append(done["qa_card"].id)
    return out
