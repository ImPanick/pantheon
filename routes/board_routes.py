# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards' routes (`B2465`): the Kanban inside Apollo, and on its own.

Boards are part of Apollo, so Apollo's switches are theirs: the Assistant's
switch for everyone and the person's own (`can_use_assistant`). Every route
is the signed-in person's: a board they neither own nor share answers 404,
the same as one that does not exist.

  GET    /api/boards                          the person's boards, owned then shared
  POST   /api/boards                          a new board with the six standard columns
  GET    /api/boards/{id}                     the board, its columns and cards (`?done=0`)
  PATCH  /api/boards/{id}                     its settings, members, archive
  POST   /api/boards/{id}/columns             a column; PATCH/DELETE …/columns/{column}
  POST   /api/boards/{id}/stages              a sprint or phase (`B2710`); PATCH/DELETE
                                              …/stages/{stage}, POST …/start, …/finish
  GET    /api/boards/dates                    sprints, phases and due cards between two days
  POST   /api/boards/cards/{card}/plan        use or drop the plan waiting on an epic
  POST   /api/boards/{id}/cards               a card
  GET    /api/boards/{id}/events              its feed after `since`
  GET    /api/boards/{id}/watch               the same, waiting up to `wait_ms` for news
  GET    /api/boards/cards/{card}             a card with comments, links and its goal
  PATCH  /api/boards/cards/{card}             edit; POST …/move, …/comments, …/links,
                                              …/claim, …/release
  POST   /api/boards/cards/{card}/watch       start or stop hearing about it (`B2556`)
  POST   /api/boards/cards/{card}/delegate    hand it to an Apollo goal (and start it)
  POST   /api/boards/cards/{card}/propose     a proposed lead and plan, for one press
  POST   /api/boards/cards/{card}/qa          hand QA to a model that can see
  POST   /api/boards/cards/{card}/answer      answer its goal's question
  POST   /api/boards/cards/{card}/stop        stop its goal's runs
"""

from __future__ import annotations

import asyncio
import time
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from core.database import SessionLocal  # noqa: F401  (rebound by tests through this module)
from src.auth_helpers import get_current_user
from src.boards import goals as G
from src.boards import planning as P
from src.boards import service as S
from src.boards.errors import BoardRefused
from src.apollo.errors import ApolloRefused
from src.owner_identity import REQUEST_SENTINEL_OWNERS

WATCH_MAX_MS = 25000
WATCH_STEP_S = 0.4


class BoardIn(BaseModel):
    name: str
    key: Optional[str] = None
    project_path: Optional[str] = None
    guidance: Optional[str] = None
    autopilot: Optional[str] = None
    budget_tokens: Optional[int] = None
    method: Optional[str] = None            # `B2710`
    sprint_days: Optional[int] = None


class StageIn(BaseModel):
    """A sprint or phase (`src/boards/planning.py`)."""
    name: Optional[str] = None
    goal: Optional[str] = None
    days: Optional[int] = None
    starts_on: Optional[str] = None
    ends_on: Optional[str] = None


class FinishIn(BaseModel):
    carry: Optional[str] = "next"


class UsePlanIn(BaseModel):
    use: bool = True


class ColumnIn(BaseModel):
    name: str
    kind: Optional[str] = None
    wip_limit: Optional[int] = None
    after: Optional[str] = None


class CardIn(BaseModel):
    title: str
    body: Optional[str] = None
    kind: Optional[str] = None
    priority: Optional[str] = None
    labels: Optional[List[str]] = None
    column: Optional[str] = None
    parent: Optional[str] = None
    acceptance: Optional[Any] = None
    due: Optional[str] = None
    assignee: Optional[str] = None
    stage: Optional[str] = None             # `B2710`
    points: Optional[int] = None
    starts: Optional[str] = None
    source: Optional[str] = None
    source_ref: Optional[str] = None


class MoveIn(BaseModel):
    column: str
    before: Optional[str] = None
    after: Optional[str] = None


class CommentIn(BaseModel):
    body: str
    reply_to: Optional[str] = None


class WatchIn(BaseModel):
    on: bool = True


class LinkIn(BaseModel):
    other: str
    kind: Optional[str] = "relates"


class DelegateIn(BaseModel):
    lead_agent: Optional[str] = None
    lead: Optional[Dict[str, Any]] = None
    start: bool = True
    model: Optional[str] = None
    endpoint_url: Optional[str] = None


class ProposeIn(BaseModel):
    lead_agent: Optional[str] = None
    lead: Optional[Dict[str, Any]] = None
    plan: Optional[str] = None
    why: Optional[str] = None


class AnswerIn(BaseModel):
    answer: str


class PlanIn(BaseModel):
    """A plan from the Code page's Plan mode (`src/boards/plans.py`)."""
    project: str
    session: str
    text: str = ""
    title: Optional[str] = None


def _refused(err: ApolloRefused) -> JSONResponse:
    return JSONResponse(err.body(), status_code=err.status)


def needs_you(db, board) -> int:
    """Cards that wait on a person: a goal's question, a stalled goal, or a
    proposal waiting for the press that starts it (`boardsModel.waitsOnMe`);
    and, on a board worked in sprints or phases, a sprint that is over or a
    phase ready to close (`B2710`)."""
    from core.database import Card
    done = [c.id for c in S.columns_of(db, board) if c.kind == "done"]
    q = db.query(Card).filter(Card.board_id == board.id, Card.archived == False)  # noqa: E712
    asks = q.filter(Card.flag.in_(("needs_you", "stuck"))).count()
    proposed = q.filter(Card.proposal.isnot(None), Card.goal_id.is_(None),
                        Card.column_id.notin_(done)).count()
    return asks + proposed + P.plans_waiting(db, board) + len(P.waits(db, board))


def setup_board_routes() -> APIRouter:
    from fastapi import Depends as _Depends
    from src.tool_privileges import everyone_switch as _everyone_switch, tool_privilege as _tool_privilege
    router = APIRouter(prefix="/api/boards", tags=["boards"],
                       dependencies=[_Depends(_everyone_switch("can_use_assistant")),
                                     _Depends(_tool_privilege("can_use_assistant"))])

    def _actor(request: Request) -> S.Actor:
        owner = get_current_user(request)
        if not owner or owner in REQUEST_SENTINEL_OWNERS:
            raise HTTPException(status_code=401, detail="Not authenticated")
        return S.Actor(person=owner)

    def _in_db(fn):
        import routes.board_routes as here
        db = here.SessionLocal()
        try:
            out = fn(db)
            db.commit()
            return out
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    async def _call(fn) -> Any:
        try:
            return await asyncio.to_thread(_in_db, fn)
        except ApolloRefused as err:
            return _refused(err)

    def _card_out(db, actor, card) -> Dict[str, Any]:
        out = S.card_view(db, actor, card.id)
        dup = getattr(card, "_possible_duplicate", None)
        if dup is not None:
            out["possible_duplicate"] = {"id": dup.id, "ref": f"{out['board']['key']}-{dup.number}",
                                         "title": dup.title}
        return out

    def _nudged(out: Any) -> Any:
        """After a committed write that may give Apollo work (a new card, a
        move, a board put on Auto), pulse now rather than at the next round."""
        if isinstance(out, dict):
            from src.boards.pulse import nudge
            nudge()
        return out

    async def _start(runs) -> int:
        from src.apollo.tool import start_run
        started = 0
        for run in runs or ():
            if run and await start_run(run):
                started += 1
        return started

    # ── boards ──────────────────────────────────────────────────────────────

    @router.get("")
    async def list_boards(request: Request, archived: bool = False):
        actor = _actor(request)

        def read(db):
            out = []
            for b in S.boards_for(db, actor.person, include_archived=archived):
                cols = S.columns_of(db, b)
                d = S.board_dict(b, actor, cols, _counts(db, b))
                d["needs_you"] = needs_you(db, b)
                out.append(d)
            return {"boards": out}
        return await _call(read)

    def _counts(db, board) -> Dict[str, int]:
        from core.database import Card
        from sqlalchemy import func
        rows = (db.query(Card.column_id, func.count(Card.id))
                .filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                        Card.kind != "epic")            # an epic isn't in a column (`B2710`)
                .group_by(Card.column_id).all())
        return {cid: n for cid, n in rows}

    @router.post("")
    async def create_board(request: Request, body: BoardIn):
        actor = _actor(request)

        def write(db):
            b = S.create_board(db, actor, name=body.name, key=body.key, project_path=body.project_path,
                               guidance=body.guidance, autopilot=body.autopilot,
                               budget_tokens=body.budget_tokens, method=body.method,
                               sprint_days=body.sprint_days)
            return S.view(db, actor, b.id)
        return await _call(write)

    @router.get("/dates")
    async def board_dates(request: Request, start: str, end: str):
        """`B2710`. Every sprint, phase and dated card between two days, on the
        boards the person sees: what the Calendar draws beside their events."""
        actor = _actor(request)
        return await _call(lambda db: {"dates": P.dates_for(db, actor.person, start, end)})

    @router.get("/cards/{card_id}")
    async def get_card(request: Request, card_id: str):
        actor = _actor(request)
        return await _call(lambda db: S.card_view(db, actor, card_id))

    @router.get("/{board_id}")
    async def get_board(request: Request, board_id: str, done: bool = True, archived: bool = False):
        actor = _actor(request)
        return await _call(lambda db: S.view(db, actor, board_id, include_done=done,
                                             include_archived=archived))

    @router.patch("/{board_id}")
    async def patch_board(request: Request, board_id: str):
        actor = _actor(request)
        fields = await _json(request)
        if "members" in fields:
            _known_people(request, fields["members"])

        def write(db):
            S.update_board(db, actor, board_id, fields)
            return S.view(db, actor, board_id)
        out = await _call(write)
        return _nudged(out) if {"autopilot", "method"} & set(fields) else out

    def _known_people(request: Request, members: Any) -> None:
        """A board is shared only with people who have an account here."""
        auth = getattr(request.app.state, "auth_manager", None)
        users = getattr(auth, "users", None) if auth is not None else None
        if not isinstance(members, list) or users is None:
            return
        for m in members:
            name = (m or {}).get("name") if isinstance(m, dict) else None
            if name and name not in users:
                raise HTTPException(status_code=400, detail=f"There's no account named “{name}” here.")

    # ── columns ─────────────────────────────────────────────────────────────

    @router.post("/{board_id}/columns")
    async def add_column(request: Request, board_id: str, body: ColumnIn):
        actor = _actor(request)

        def write(db):
            S.add_column(db, actor, board_id, name=body.name, kind=body.kind,
                         wip_limit=body.wip_limit, after=body.after)
            return S.view(db, actor, board_id)
        return await _call(write)

    @router.patch("/{board_id}/columns/{column_id}")
    async def patch_column(request: Request, board_id: str, column_id: str):
        actor = _actor(request)
        fields = await _json(request)

        def write(db):
            S.update_column(db, actor, board_id, column_id, fields)
            return S.view(db, actor, board_id)
        return await _call(write)

    @router.delete("/{board_id}/columns/{column_id}")
    async def delete_column(request: Request, board_id: str, column_id: str):
        actor = _actor(request)

        def write(db):
            S.remove_column(db, actor, board_id, column_id)
            return S.view(db, actor, board_id)
        return await _call(write)

    # ── sprints and phases (`B2710`) ─────────────────────────────────────────

    def _planned(board_id: str, actor: S.Actor, change):
        """One change to the board's plan; answers the board as it is after."""
        def write(db):
            change(db)
            db.flush()
            return S.view(db, actor, board_id)
        return write

    @router.post("/{board_id}/stages")
    async def add_stage(request: Request, board_id: str, body: StageIn):
        actor = _actor(request)
        return await _call(_planned(board_id, actor, lambda db: P.add_stage(
            db, actor, board_id, name=body.name, goal=body.goal, days=body.days,
            starts_on=body.starts_on, ends_on=body.ends_on)))

    @router.patch("/{board_id}/stages/{stage_id}")
    async def patch_stage(request: Request, board_id: str, stage_id: str):
        actor = _actor(request)
        fields = await _json(request)
        return await _call(_planned(board_id, actor, lambda db: P.update_stage(
            db, actor, board_id, stage_id, fields)))

    @router.delete("/{board_id}/stages/{stage_id}")
    async def delete_stage(request: Request, board_id: str, stage_id: str):
        actor = _actor(request)
        return await _call(_planned(board_id, actor, lambda db: P.remove_stage(
            db, actor, board_id, stage_id)))

    @router.post("/{board_id}/stages/{stage_id}/start")
    async def start_stage(request: Request, board_id: str, stage_id: str):
        actor = _actor(request)
        holder: Dict[str, Any] = {}

        def change(db):
            holder.update(P.start_stage(db, actor, board_id, stage_id))
        out = await _call(_planned(board_id, actor, change))
        if isinstance(out, dict):
            out["ready"], out["waiting"] = holder["ready"], holder["waiting"]
        return _nudged(out)

    @router.post("/{board_id}/stages/{stage_id}/finish")
    async def finish_stage(request: Request, board_id: str, stage_id: str, body: Optional[FinishIn] = None):
        actor = _actor(request)
        holder: Dict[str, Any] = {}
        carry = body.carry if body is not None else "next"

        def change(db):
            got = P.finish_stage(db, actor, board_id, stage_id, carry=carry)
            holder.update(summary=got["summary"], carried=got["carried"], opened=got["opened"],
                          next=got["next"].name if got["next"] is not None else None)
        out = await _call(_planned(board_id, actor, change))
        if isinstance(out, dict):
            out["finished"] = dict(holder)
        return _nudged(out)

    @router.post("/cards/{card_id}/plan")
    async def answer_plan(request: Request, card_id: str, body: Optional[UsePlanIn] = None):
        """Use the plan waiting on an epic, or drop it."""
        actor = _actor(request)
        use = True if body is None else body.use

        def write(db):
            got = (P.use_plan if use else P.drop_plan)(db, actor, card_id)
            db.flush()
            return S.card_view(db, actor, got["epic"].id)
        out = await _call(write)
        return _nudged(out)

    # ── cards ───────────────────────────────────────────────────────────────

    @router.post("/{board_id}/cards")
    async def add_card(request: Request, board_id: str, body: CardIn):
        actor = _actor(request)

        def write(db):
            card = S.add_card(db, actor, board_id, title=body.title, body=body.body, kind=body.kind,
                              priority=body.priority, labels=body.labels, column=body.column,
                              parent=body.parent, acceptance=body.acceptance, due=body.due,
                              assignee=body.assignee, stage=body.stage, points=body.points,
                              starts=body.starts, source=body.source, source_ref=body.source_ref)
            return _card_out(db, actor, card)
        return _nudged(await _call(write))

    @router.patch("/cards/{card_id}")
    async def patch_card(request: Request, card_id: str):
        actor = _actor(request)
        fields = await _json(request)

        def write(db):
            card = S.update_card(db, actor, card_id, fields)
            return S.card_view(db, actor, card.id)
        return await _call(write)

    @router.post("/cards/{card_id}/move")
    async def move_card(request: Request, card_id: str, body: MoveIn):
        actor = _actor(request)

        def write(db):
            card = S.move_card(db, actor, card_id, body.column, before=body.before, after=body.after)
            return S.card_view(db, actor, card.id)
        return _nudged(await _call(write))

    @router.post("/cards/{card_id}/comments")
    async def add_comment(request: Request, card_id: str, body: CommentIn):
        actor = _actor(request)

        def write(db):
            S.comment(db, actor, card_id, body.body, reply_to=body.reply_to)
            return S.card_view(db, actor, card_id)
        return await _call(write)

    @router.post("/cards/{card_id}/links")
    async def add_link(request: Request, card_id: str, body: LinkIn):
        actor = _actor(request)

        def write(db):
            S.link(db, actor, card_id, body.other, body.kind)
            return S.card_view(db, actor, card_id)
        return await _call(write)

    @router.post("/cards/{card_id}/claim")
    async def claim_card(request: Request, card_id: str):
        actor = _actor(request)
        return await _call(lambda db: S.card_view(db, actor, S.claim(db, actor, card_id).id))

    @router.post("/cards/{card_id}/release")
    async def release_card(request: Request, card_id: str):
        actor = _actor(request)
        return await _call(lambda db: S.card_view(db, actor, S.release(db, actor, card_id).id))

    @router.post("/cards/{card_id}/watch")
    async def watch_card(request: Request, card_id: str, body: Optional[WatchIn] = None):
        actor = _actor(request)
        on = True if body is None else body.on
        return await _call(lambda db: S.card_view(db, actor, S.watch(db, actor, card_id, on).id))

    # ── Apollo ──────────────────────────────────────────────────────────────

    @router.post("/cards/{card_id}/delegate")
    async def delegate_card(request: Request, card_id: str, body: Optional[DelegateIn] = None):
        actor = _actor(request)
        body = body or DelegateIn()
        holder: Dict[str, Any] = {}

        def write(db):
            got = G.delegate(db, actor, card_id, lead_agent=body.lead_agent, lead=body.lead,
                             start=body.start, model=body.model, endpoint_url=body.endpoint_url,
                             auth_manager=getattr(request.app.state, "auth_manager", None))
            holder["run"], holder["why"] = got["run"], got["why"]
            holder["goal"] = got["goal"].id
            return got["card"].id
        cid = await _call(write)
        if not isinstance(cid, str):
            return cid
        started = await _start([holder.get("run")]) if holder.get("run") else 0
        if holder.get("run") and not started:
            from src.apollo import runs
            await asyncio.to_thread(_in_db, lambda db: runs.did_not_start(
                db, actor.person, holder["goal"], scheduled=[holder["run"]]))
        out = await _call(lambda db: S.card_view(db, actor, cid))
        if isinstance(out, dict):
            out["started"] = bool(started)
            if holder.get("why"):
                out["why"] = holder["why"]
        return out

    @router.post("/cards/{card_id}/propose")
    async def propose_card(request: Request, card_id: str, body: ProposeIn):
        actor = _actor(request)

        def write(db):
            card = G.propose(db, actor, card_id, lead_agent=body.lead_agent, lead=body.lead,
                             plan=body.plan, why=body.why)
            return S.card_view(db, actor, card.id)
        return await _call(write)

    @router.post("/cards/{card_id}/qa")
    async def hand_qa(request: Request, card_id: str):
        """Hand QA to a model that can see (`src/boards/qa.py`)."""
        actor = _actor(request)
        holder: Dict[str, Any] = {}

        def write(db):
            from src.boards import qa as Q
            got = Q.hand(db, actor, card_id)
            holder["why"], holder["filed"] = got["why"], got["qa_card"] is not None
            return S.card_view(db, actor, got["card"].id)
        out = await _call(write)
        if isinstance(out, dict):
            if holder.get("why"):
                out["why"] = holder["why"]
            if holder.get("filed"):
                from src.boards.pulse import nudge
                nudge()             # an Auto board starts the tester in this round
        return out

    @router.post("/cards/{card_id}/answer")
    async def answer_card(request: Request, card_id: str, body: AnswerIn):
        actor = _actor(request)
        # `B3010`. The box asks for the card's lead, and what is typed in it
        # may be for Apollo: then the card keeps its question.
        from src.apollo import passback
        door = None
        if passback.may_be_for_apollo(body.answer):
            goal = await _call(lambda db: G.asking_goal(db, actor, card_id))
            if isinstance(goal, str):
                door = await passback.typed(request, actor.person, body.answer, task_id=goal,
                                            how={"door": "card", "card_id": card_id})
        if door is not None and door.gone:
            out = await _call(lambda db: S.card_view(db, actor, card_id))
            return {**out, "started": False, "handed": passback.handed(door)} if isinstance(out, dict) else out
        out = await _answer_card(request, actor, card_id, body.answer, beside=door.line if door else "")
        if door is not None and door.note and isinstance(out, dict):
            out["handed"] = passback.handed(door)
        return out

    async def _card_door(request: Request, *, words: str, how: Dict[str, Any]) -> None:
        out = await _answer_card(request, _actor(request), str(how.get("card_id") or ""), words)
        if isinstance(out, JSONResponse):
            raise ApolloRefused("That card isn't waiting on an answer any more.")

    from src.apollo.passback import DOORS as _passback_doors
    _passback_doors["card"] = _card_door

    async def _answer_card(request: Request, actor, card_id: str, words: str, beside: str = ""):
        holder: Dict[str, Any] = {}

        def write(db):
            got = G.answer(db, actor, card_id, words, beside=beside,
                           auth_manager=getattr(request.app.state, "auth_manager", None))
            goal = got["goal"]
            holder.update(runs=got["runs"], owner=goal.owner, goal=goal.id, restart_id=goal.restart_id)
            return got["card"].id
        cid = await _call(write)
        if not isinstance(cid, str):
            return cid
        started = await _start(holder.get("runs"))
        if holder.get("runs") and not started:
            # An editor can answer the card. Its goal still belongs to its keeper.
            from src.apollo import runs
            await asyncio.to_thread(_in_db, lambda db: runs.did_not_start(
                db, holder["owner"], holder["goal"], scheduled=holder["runs"], restart_id=holder["restart_id"]))
        out = await _call(lambda db: S.card_view(db, actor, cid))
        if isinstance(out, dict):
            out["started"] = bool(started)
        return out

    @router.post("/cards/{card_id}/stop")
    async def stop_card(request: Request, card_id: str):
        actor = _actor(request)
        holder: Dict[str, Any] = {}

        def write(db):
            got = G.stop(db, actor, card_id)
            holder["runs"] = got["runs"]
            return got["card"].id
        cid = await _call(write)
        if not isinstance(cid, str):
            return cid
        from src.event_bus import get_task_scheduler
        scheduler = get_task_scheduler()
        for run in holder.get("runs") or ():
            try:
                if scheduler is not None:
                    await scheduler.stop_task(run)
            except Exception:
                # The goal is already sealed by the write above; a run that has
                # finished or vanished meanwhile has nothing left to stop.
                pass
        return await _call(lambda db: S.card_view(db, actor, cid))

    # ── a plan from the Code page ───────────────────────────────────────────

    @router.post("/plans")
    async def file_plan(request: Request, body: PlanIn):
        """File (or refile) a Code chat's finished plan on its project's board."""
        actor = _actor(request)
        from src.boards import plans as PL
        return await _call(lambda db: PL.file_plan(db, actor, project=body.project, session=body.session,
                                                   text=body.text, title=body.title))

    @router.post("/plans/go")
    async def start_plan(request: Request, body: PlanIn):
        """The person concurred with the plan: its cards go to In progress, held
        by the chat's agent, which ticks them as it builds."""
        actor = _actor(request)
        from src.boards import plans as PL
        return await _call(lambda db: PL.start_plan(db, actor, project=body.project, session=body.session))

    # ── the repository's issues ─────────────────────────────────────────────

    @router.get("/{board_id}/issues")
    async def board_issues(request: Request, board_id: str):
        """Whether the board is linked to its repository's issues, to which,
        and when it last synced."""
        actor = _actor(request)
        from src.boards import issues as I
        return await _call(lambda db: I.status(db, actor, board_id))

    @router.post("/{board_id}/issues")
    async def sync_issues(request: Request, board_id: str):
        """Link the board (its project folder's remote, or `repo`) and bring its
        open issues on as Inbox cards; on a linked board, sync now."""
        actor = _actor(request)
        try:
            body = await request.json()
        except Exception:
            body = {}
        repo = body.get("repo") if isinstance(body, dict) else None
        from src.boards import issues as I
        try:
            got = await I.sync_board(actor, board_id, repo=repo)
        except ApolloRefused as err:
            return _refused(err)
        status = await _call(lambda db: I.status(db, actor, board_id))
        return {**(status if isinstance(status, dict) else {}), **got}

    @router.delete("/{board_id}/issues")
    async def unlink_issues(request: Request, board_id: str):
        """Stop syncing; the cards stay."""
        actor = _actor(request)
        from src.boards import issues as I
        return await _call(lambda db: I.unlink(db, actor, board_id))

    # ── the feed ────────────────────────────────────────────────────────────

    @router.get("/{board_id}/events")
    async def board_events(request: Request, board_id: str, since: int = 0, card: Optional[str] = None):
        actor = _actor(request)
        return await _call(lambda db: S.events_since(db, actor, board_id, since, card_id=card))

    @router.get("/{board_id}/watch")
    async def board_watch(request: Request, board_id: str, since: int = 0, wait_ms: int = 20000):
        """What happened on the board after `since`, as soon as anything has:
        an open board, Apollo's deck and the Code window see an agent's move
        within a second without asking card by card."""
        actor = _actor(request)
        until = time.monotonic() + max(0, min(int(wait_ms or 0), WATCH_MAX_MS)) / 1000.0
        while True:
            got = await _call(lambda db: S.events_since(db, actor, board_id, since))
            if not isinstance(got, dict) or got.get("events") or time.monotonic() >= until:
                return got
            if await request.is_disconnected():
                return got
            # A short look-again inside one request, not a schedule: it
            # stops at the first news, and jitter keeps many open boards
            # from asking the database in step.
            from src.jitter import sleep_jittered
            await sleep_jittered(WATCH_STEP_S)

    return router


async def _json(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="Send the changes as a JSON object.")
    if not isinstance(body, dict):
        raise HTTPException(status_code=400, detail="Send the changes as a JSON object.")
    return body
