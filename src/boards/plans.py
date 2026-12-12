# SPDX-License-Identifier: AGPL-3.0-or-later
"""A plan made in the Code IDE's Plan mode, filed on the project's board
(`B2465`, Boards phase three).

The owner's idea, 2026-12-09: "When talking to the LLM in the IDE with the
Plan mode flagged, the plan is also a Kanban board piece generated... Or
several as DevOps plans - this helps CI/CD immensely."

- **Filing.** When the IDE's plan gate shows (the newest Plan-mode reply is a
  finished plan, `codeChatModel.planReady`), the plan goes on the board bound
  to the project's folder, made for it if there is none. Each part of the
  plan with its own heading and two or more numbered steps is a card (so a
  plan for CI, one for the deploy and one for the rollback are three), its
  steps the card's checklist; a plan with no such headings is one card. The
  cards land in Backlog, labelled `plan`, with the plan's text as their body.
- **Revising.** Filing the same chat's plan again updates its cards in place,
  by `source_ref` (`plan:<chat>#<part>`): a step whose words are unchanged
  keeps its tick, and a part the new plan dropped is archived if no one has
  started it.
- **Going.** When the person concurs, the cards are held for the chat's agent
  and moved to In progress, so the build ticks each step with the `board`
  tool and moves the card to Review when its steps are done.

Parsing is plain text work, no model, so every model's plan files the same way.
"""

from __future__ import annotations

import posixpath
import re
from typing import Any, Dict, List, Optional

from src.boards import service as S
from src.boards.errors import BoardRefused

#: A top-level numbered step: "1. Do it" or "2) Do it", at most one space in.
_STEP = re.compile(r"^ ?(\d{1,3})[.)]\s+(.+?)\s*$")
#: A part's heading: markdown `#`, a whole bold line, or a short line ending in ":".
_HEADING = re.compile(r"^\s*(?:#{1,6}\s+(?P<h>.+?)\s*#*\s*|\*\*(?P<b>[^*]{2,120})\*\*:?\s*|"
                      r"__(?P<u>[^_]{2,120})__:?\s*|(?P<c>[^\s\-*+|>`][^\n]{1,80}):)\s*$")
#: Parts that are about the plan rather than steps to carry out.
_NOT_A_PART = re.compile(r"\b(risks?|questions?|assumptions?|notes?|context|summary|background|"
                         r"why|out of scope|non-goals?|alternatives?|considered|findings?|"
                         r"what i (?:found|read)|next step)\b", re.I)
#: Words that make a part a DevOps card rather than a task.
_OPS = re.compile(r"\b(ci|cd|ci/cd|pipeline|deploy\w*|release|rollback|roll back|helm|k8s|"
                  r"kubernetes|docker\w*|compose|terraform|workflow|actions|infra\w*|monitor\w*)\b", re.I)
_MARK = re.compile(r"\*\*|__|`")

LABEL = "plan"
REF = "plan:{session}#{part}"
MIN_STEPS = 2


def _clean(text: str) -> str:
    return _MARK.sub("", text).strip().rstrip(":").strip()


def _clip(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def parse(text: Any, *, title: Any = None) -> List[Dict[str, Any]]:
    """The plan's parts, in order: `[{"title", "steps", "body", "kind"}]`.
    A part is a heading with two or more numbered steps under it; with no such
    part, the plan's numbered steps are one part named `title`."""
    lines = str(text or "").replace("\r\n", "\n").split("\n")
    parts: List[Dict[str, Any]] = []
    loose: List[str] = []
    head: Optional[str] = None
    current: Optional[Dict[str, Any]] = None
    for line in lines:
        if re.match(r"^\s*next step\s*:", line, re.I):
            current = None
            continue
        step = _STEP.match(line)
        if step:
            words = _clean(step.group(2))
            if not words:
                continue
            if head is not None and current is None:
                current = {"title": head, "steps": [], "lines": [f"## {head}"]}
                parts.append(current)
            if current is not None:
                current["steps"].append(words)
                current["lines"].append(line)
            else:
                loose.append(words)
            continue
        found = _HEADING.match(line) if line.strip() else None
        if found:
            head = _clean(next(g for g in found.groups() if g))
            current = None
            continue
        if current is not None and line.strip():
            current["lines"].append(line)
    kept = [p for p in parts if len(p["steps"]) >= MIN_STEPS and not _NOT_A_PART.search(p["title"])]
    named = _clean(str(title or "")) or "Plan"
    if len(kept) == 1 and not loose:
        # One part under a heading such as "Plan" or "## Steps": the chat names it better.
        only = kept[0]
        if re.fullmatch(r"(?:the\s+)?(?:plan|steps|implementation(?: plan)?|approach)", only["title"], re.I):
            only["title"] = named
    if not kept:
        every = [s for p in parts for s in p["steps"]] + loose
        if len(every) < MIN_STEPS:
            return []
        kept = [{"title": named, "steps": every, "lines": [str(text or "")]}]
    out = []
    for p in kept:
        body = "\n".join(p["lines"]).strip()
        out.append({"title": _clip(p["title"], S.TITLE_MAX),
                    "steps": [_clip(s, S.ACCEPT_LINE_MAX) for s in p["steps"]][: S.ACCEPT_MAX],
                    "body": body[: S.BODY_MAX - 400],
                    "kind": "ops" if _OPS.search(p["title"]) else "task"})
    return out


# ── the board for a project ──────────────────────────────────────────────────

def board_for_project(db, actor: S.Actor, project: Any, *, make: bool = True):
    """The person's board bound to this Code project, made (named for the
    folder) when there is none and `make` is set."""
    from core.database import Board
    path = S._line(project, 400, "A project", required=True)
    rows = (db.query(Board).filter(Board.project_path == path, Board.archived == False)  # noqa: E712
            .order_by(Board.created_at).all())
    for b in rows:
        if S.role_of(b, actor.person) in ("owner", "admin", "editor"):
            return b
    if not make:
        return None
    name = posixpath.basename(path.replace("\\", "/").rstrip("/")) or "Project"
    return S.create_board(db, actor, name=name[: S.NAME_MAX], project_path=path)


def _ref(session: str, part: int) -> str:
    return REF.format(session=session, part=part)


def _filed(db, board, session: str) -> Dict[str, Any]:
    from core.database import Card
    prefix = REF.format(session=session, part="")
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.source_ref.like(prefix.replace("%", r"\%") + "%", escape="\\"))
            .all())
    return {c.source_ref: c for c in rows}


def _merge_ticks(steps: List[str], old: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    done = {o.get("text"): bool(o.get("done")) for o in old or []}
    return [{"text": s, "done": done.get(s, False)} for s in steps]


def file_plan(db, actor: S.Actor, *, project: Any, session: Any, text: Any,
              title: Any = None) -> Dict[str, Any]:
    """File (or refile) a chat's plan on the project's board. Returns
    `{"board", "key", "cards": [{"ref", "title", "steps"}], "archived"}`."""
    if actor.is_agent:
        raise BoardRefused("A plan is filed from the Code page, by the person planning.", 403)
    sid = S._line(session, 120, "A chat", required=True)
    parts = parse(text, title=title)
    if not parts:
        raise BoardRefused("That plan has no numbered steps to file.", 400)
    board = board_for_project(db, actor, project)
    have = _filed(db, board, sid)
    cards: List[Dict[str, Any]] = []
    for i, part in enumerate(parts, 1):
        ref = _ref(sid, i)
        card = have.pop(ref, None)
        if card is None:
            card = S.add_card(db, actor, board.id, title=part["title"], body=part["body"],
                              kind=part["kind"], labels=[LABEL], column="backlog",
                              acceptance=part["steps"], source="ide", source_ref=ref)
        else:
            old = S._json_list(card.acceptance)
            S.update_card(db, actor, card.id, {"title": part["title"], "body": part["body"],
                                               "kind": part["kind"],
                                               "acceptance": _merge_ticks(part["steps"], old)})
        cards.append({"id": card.id, "ref": f"{board.key}-{card.number}", "title": card.title,
                      "steps": len(part["steps"])})
    archived = []
    for card in have.values():
        # A part the revised plan dropped: gone if no one started it, kept if they did.
        if S._column_kind(db, card) in ("backlog", "ready") and not card.goal_id and not card.delegate:
            S.update_card(db, actor, card.id, {"archived": True})
            archived.append(f"{board.key}-{card.number}")
    return {"board": board.id, "key": board.key, "cards": cards, "archived": archived}


def start_plan(db, actor: S.Actor, *, project: Any, session: Any,
               agent: str = "chat") -> Dict[str, Any]:
    """The person concurred: the chat's agent holds the plan's cards and they
    move to In progress. Returns `{"key", "cards": [refs], "held": [why]}`."""
    if actor.is_agent:
        raise BoardRefused("A plan is started from the Code page, by the person planning.", 403)
    sid = S._line(session, 120, "A chat", required=True)
    board = board_for_project(db, actor, project, make=False)
    if board is None:
        return {"key": None, "cards": [], "held": []}
    worker = S.Actor(person=actor.person, agent=agent)
    started, held = [], []
    for ref, card in sorted(_filed(db, board, sid).items(), key=lambda kv: kv[1].number):
        name = f"{board.key}-{card.number}"
        here = S._column_kind(db, card)
        if here in ("review", "done") or card.goal_id:
            continue
        if card.delegate != worker.agent:
            try:
                S.claim(db, worker, card.id)
            except BoardRefused as refused:
                held.append(f"{name}: {refused.sentence}")
                continue
        if here != "in_progress":
            try:
                S.move_card(db, actor, card.id, "in_progress")
                db.flush()      # the next card's WIP check counts this one
            except BoardRefused as refused:
                # In progress is at its WIP limit: the card waits, held, where it is.
                held.append(f"{name}: {refused.sentence}")
        started.append(name)
    return {"key": board.key, "cards": started, "held": held}


# ── the chat that holds them ─────────────────────────────────────────────────
#
# The owner's Code run, 2026-12-12: a plan's go-ahead named KI-1 and told the
# build to tick it with `board`, but the build's turns were offered the
# workspace's coding tools alone, so the model said "the board tool isn't among
# my available tools this turn". A chat whose agent holds unfinished plan cards
# keeps `board` in reach on every turn, and is told which cards they are.

def held_in_chat(db, owner: Any, session: Any, agent: str = "chat") -> List[Dict[str, Any]]:
    """The cards of this chat's plan that its agent holds and that are not
    Done or archived, on boards `owner` may edit: `[{"ref", "title", "column"}]`."""
    from core.database import Board, Card
    sid = str(session or "").strip()[:120]
    if not owner or not sid:
        return []
    prefix = REF.format(session=sid, part="")
    rows = (db.query(Card, Board).join(Board, Board.id == Card.board_id)
            .filter(Card.archived == False, Board.archived == False,  # noqa: E712
                    Card.delegate == agent,
                    Card.source_ref.like(prefix.replace("%", r"\%") + "%", escape="\\"))
            .order_by(Card.number).all())
    out: List[Dict[str, Any]] = []
    for card, board in rows:
        if S.role_of(board, str(owner)) not in ("owner", "admin", "editor"):
            continue
        column = S._column_kind(db, card)
        if column == "done":
            continue
        out.append({"ref": f"{board.key}-{card.number}", "title": card.title, "column": column})
    return out


def held_note(cards: List[Dict[str, Any]]) -> str:
    """What the chat's model is told about the cards it holds, or ''."""
    if not cards:
        return ""
    lines = [f"- {c['ref']}: {c['title']} ({str(c['column']).replace('_', ' ')})" for c in cards]
    return ("You hold these plan cards on the project's board:\n" + "\n".join(lines) + "\n"
            "As you finish each step, tick it with the `board` tool, for example "
            '{"action": "tick", "card": "' + cards[0]["ref"] + '", "item": 1}, and move a card '
            'to review when all its steps are done: {"action": "move", "card": "'
            + cards[0]["ref"] + '", "column": "review"}.')


def with_note(messages: List[Dict[str, Any]], note: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`note` just before the newest user message, so the cached prefix stays."""
    out = list(messages or [])
    end = len(out) - 1 if out and out[-1].get("role") == "user" else len(out)
    out[end:end] = [note]
    return out
