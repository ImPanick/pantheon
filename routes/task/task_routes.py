# SPDX-License-Identifier: AGPL-3.0-or-later
"""CRUD routes for scheduled tasks."""

from src.owner_ids import owned as _owned  # `B2551`: account id first
import asyncio
import json
import logging
import secrets
import uuid
from datetime import datetime
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from core.database import SessionLocal, ScheduledTask, TaskRun, CrewMember
from core.constants import internal_api_base
from src.audit_context import note_gate
from src.auth_helpers import get_current_user, request_is_a_person
from src import paced_http  # `B1014`: NO_PROXY ranges, read for every client
from src.constants import DATA_DIR, EMAIL_URGENCY_CACHE_DIR
from src.event_bus import (
    DEFAULT_TRIGGER_COUNT,
    EVENT_CATALOGUE,
    TRIGGER_FIELD_MAX_CHARS,
    TRIGGER_SOURCE_WEBHOOK,
    WEBHOOK_PAYLOAD_FIELDS,
    build_trigger,
    trigger_payload_max_chars,
)
from src.task_action_policy import (
    admin_only_action_of,
    admin_refusal_message,
    is_admin_only_delivery,
    is_admin_only_task_action,
    owner_has_admin_task_privileges,
    record_admin_refusal,
)
from src.task_scheduler import (
    HOUSEKEEPING_DEFAULTS,
    build_task_graph,
    compute_next_run,
    task_edges,
    is_test_run_log,
    retry_of_log,
)
from routes.prefs_routes import _load_for_user, _save_for_user

logger = logging.getLogger(__name__)


def _maybe_cascade_calendar_event(task) -> None:
    """Delete the linked calendar event when a cookbook_serve task is
    removed. Two lookup strategies:

      1. PRIMARY — `cookbook_event_uid` marker stashed in task.prompt
         by cookbookSchedule.js right after creating the event. Direct
         UID match, no ambiguity.

      2. FALLBACK — for tasks created before the marker was wired up
         (or when the PATCH to add the marker failed silently), scan
         the Forge calendar for events whose summary equals the
         task name and delete the matches.

    Best-effort throughout: errors are logged but never block the task
    deletion itself."""
    if not task or task.task_type != "action" or task.action != "cookbook_serve":
        return

    import httpx
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
    headers = {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}
    if task.owner:
        headers["X-Pantheon-Owner"] = task.owner

    # Strategy 1: explicit UID marker in prompt.
    event_uid = ""
    if task.prompt:
        try:
            cfg = json.loads(task.prompt)
            if isinstance(cfg, dict):
                event_uid = (cfg.get("cookbook_event_uid") or "").strip()
        except Exception:
            pass

    def _try_delete(uid: str) -> bool:
        try:
            with httpx.Client(timeout=10,
                              mounts=paced_http.direct_mounts(internal_api_base())) as client:
                r = client.delete(
                    f"{internal_api_base()}/api/calendar/events/{uid}",
                    headers=headers,
                )
                if r.status_code >= 400:
                    logger.info(
                        f"task delete: cascade calendar event {uid} returned "
                        f"HTTP {r.status_code}"
                    )
                    return False
                return True
        except Exception as e:
            logger.warning(f"task delete: cascade calendar event {uid} failed: {e}")
            return False

    if event_uid:
        _try_delete(event_uid)
        return

    # Strategy 2: scan the Forge calendar for matching summaries.
    # Only runs for tasks missing the marker (old tasks or PATCH failures).
    if not task.name:
        return
    try:
        with httpx.Client(timeout=10,
                          mounts=paced_http.direct_mounts(internal_api_base())) as client:
            # Find the Forge calendar.
            cal_r = client.get(f"{internal_api_base()}/api/calendar/calendars", headers=headers)
            if cal_r.status_code >= 400:
                return
            cals = (cal_r.json() or {}).get("calendars", [])
            cookbook_cal = next(
                (c for c in cals if (c.get("name") or "").lower() == "cookbook"),
                None,
            )
            if not cookbook_cal:
                return
            cal_href = cookbook_cal.get("href") or cookbook_cal.get("id") or ""
            # List events in a wide window to catch recurring + upcoming.
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            now = _dt.now(_tz.utc)
            start = (now - _td(days=30)).isoformat()
            end = (now + _td(days=365)).isoformat()
            ev_r = client.get(
                f"{internal_api_base()}/api/calendar/events",
                params={"start": start, "end": end, "calendar": cal_href},
                headers=headers,
            )
            if ev_r.status_code >= 400:
                return
            events = (ev_r.json() or {}).get("events", [])
            # Match by exact summary. Tasks named "Serve: <model>" are
            # created from the schedule modal; the event's summary mirrors
            # the task name 1:1 by design.
            target = (task.name or "").strip()
            uids_to_delete = set()
            for ev in events:
                if (ev.get("summary") or "").strip() != target:
                    continue
                uid = ev.get("uid") or ev.get("id") or ""
                # Strip the "::occurrence" suffix on recurring expansions —
                # we want to delete the MASTER once, not each instance.
                if "::" in uid:
                    uid = uid.split("::", 1)[0]
                if uid:
                    uids_to_delete.add(uid)
            for uid in uids_to_delete:
                _try_delete(uid)
            if uids_to_delete:
                logger.info(
                    f"task delete: cascade matched {len(uids_to_delete)} calendar event(s) "
                    f"by summary fallback for task {task.id} ({target!r})"
                )
    except Exception as e:
        logger.warning(f"task delete: cascade fallback scan failed: {e}")


class TaskCreate(BaseModel):
    name: Optional[str] = None
    prompt: Optional[str] = None
    task_type: str = "llm"                        # "llm" | "action" | "research"
    action: Optional[str] = None                  # builtin action name
    schedule: Optional[str] = None                # "once" | "daily" | "weekly" | "monthly" | "cron"
    scheduled_time: str = "09:00"                 # HH:MM
    scheduled_day: Optional[int] = None           # day-of-week (0=Mon) or day-of-month
    scheduled_date: Optional[str] = None          # ISO datetime for "once"
    cron_expression: Optional[str] = None         # cron string e.g. "*/5 * * * *"
    trigger_type: str = "schedule"                # "schedule" | "event" | "webhook" | "manual" (`B1853`)
    trigger_event: Optional[str] = None           # e.g. "session_created"
    trigger_count: Optional[int] = None           # fire every N events
    output_target: str = "session"
    model: Optional[str] = None
    endpoint_url: Optional[str] = None
    then_task_id: Optional[str] = None            # chain: run this task after success
    # `P8-28`. The other branch — run this one when the run did NOT succeed.
    # Validated by the same function, for the same reasons, so the two edges
    # cannot end up under different rules.
    else_task_id: Optional[str] = None            # chain: run this task after failure
    notifications_enabled: Optional[bool] = None  # None lets action-specific defaults apply
    character_id: Optional[str] = None             # built-in persona id (PERSONAS) — biases output voice
    # Assign the task to a crew member (personal assistant / custom crew).
    # The executor already honours this — verified against the source, not
    # assumed: `TaskScheduler._execute_llm_task` loads the row and takes its
    # `personality` as the system prompt, plus `model`, `endpoint_url` and the
    # `enabled_tools` allowlist; `TaskScheduler._deliver_task_result` resolves
    # the delivery session's model/endpoint from it; `_resolve_task_timezone`
    # reads its IANA timezone so the schedule fires in the crew member's local
    # time. Empty string clears the link.
    #
    # `P8-32`, 2026-09-19: **every line number in this block was stale** and
    # one of them by three weeks. `B807`: the other four, which `P8-32` left,
    # pointed at a stale-run branch, a comment, the foreground gate and a
    # notify comment — none of them what the sentence claimed. Every one is a
    # name now (`src/task_scheduler.py`), because a number copied into prose
    # is a number that goes stale the next time anybody adds a function
    # (`Law 6`); `tests/test_task_comments_cite_names_not_line_numbers.py`
    # holds the task code to that.
    crew_member_id: Optional[str] = None
    # `P8-32`. The three things a task could not say about its own execution.
    # All three are optional and all three mean "no opinion" when omitted,
    # which is what every task in every existing install means.
    tz_name: Optional[str] = None                 # IANA zone, e.g. "Australia/Sydney"
    max_retries: Optional[int] = None             # extra attempts at a FAILED occurrence
    timeout_seconds: Optional[int] = None         # wall clock for one run; 0/None = none
    # `B1475`. The declared networks its runs may reach (names; "internet" for
    # every address in none). Omitted or [] — no scope, as every task was.
    networks: Optional[List[str]] = None


class TaskUpdate(BaseModel):
    name: Optional[str] = None
    prompt: Optional[str] = None
    task_type: Optional[str] = None
    action: Optional[str] = None
    schedule: Optional[str] = None
    scheduled_time: Optional[str] = None
    scheduled_day: Optional[int] = None
    scheduled_date: Optional[str] = None
    cron_expression: Optional[str] = None
    trigger_type: Optional[str] = None
    trigger_event: Optional[str] = None
    trigger_count: Optional[int] = None
    output_target: Optional[str] = None
    model: Optional[str] = None
    endpoint_url: Optional[str] = None
    then_task_id: Optional[str] = None
    else_task_id: Optional[str] = None            # see TaskCreate.else_task_id
    notifications_enabled: Optional[bool] = None
    character_id: Optional[str] = None
    crew_member_id: Optional[str] = None          # see TaskCreate.crew_member_id
    tz_name: Optional[str] = None                 # see TaskCreate.tz_name; "" clears it
    max_retries: Optional[int] = None             # see TaskCreate.max_retries
    timeout_seconds: Optional[int] = None         # see TaskCreate.timeout_seconds
    networks: Optional[List[str]] = None          # see TaskCreate.networks; [] clears it


class QuestionAnswer(BaseModel):
    """`B1102`. A person's answer to a plain task's waiting question."""
    approval_id: str = ""
    decision: str = ""


def _display_task_name(t: ScheduledTask) -> str:
    defs = HOUSEKEEPING_DEFAULTS.get(t.action) if t.action else None
    if defs and (t.name or "") in set(defs.get("legacy_names") or []):
        return defs["name"]
    return t.name


_ASK = object()


def _workflow_id_of(t: ScheduledTask):
    """`P22-05`. The workflow a trigger task starts, or None.

    Asked only of a `workflow` task, so a row that cannot be one costs no query
    (and a tree without the workflow tables never reaches them).
    """
    if (getattr(t, "task_type", None) or "") != "workflow":
        return None
    from sqlalchemy.orm import object_session
    from src.workflow_store import workflow_ids_for
    session = object_session(t)
    return workflow_ids_for(session, [t.id]).get(t.id) if session else None


def _task_networks(t: ScheduledTask):
    """`B1475`. The task's network scope as names, or None."""
    from src.networks import scope_names
    return scope_names(getattr(t, "networks", None))


def _housekeeping_rows(session, owner=_ASK):
    """`B1493`. Every housekeeping-action row of `owner` (of everyone, when
    no owner is given) — what `housekeeping_builtin_ids` reads, in one query,
    unfiltered by status so a paused built-in still counts."""
    q = session.query(ScheduledTask).filter(
        ScheduledTask.task_type == "action",
        ScheduledTask.action.in_(list(HOUSEKEEPING_DEFAULTS.keys())))
    if owner is not _ASK:
        q = q.filter(ScheduledTask.owner.is_(None) if owner is None
                     else ScheduledTask.owner == owner)
    return q.all()


def _is_builtin(t: ScheduledTask) -> bool:
    """`B1493`. Is this row a built-in housekeeping task — asked of one row.
    It was `action in HOUSEKEEPING_DEFAULTS`, so a task a person made with one
    of those actions ("Tidy memories", `consolidate_memory`, on a webhook) was
    served `is_builtin: true`: its card said *built-in* and offered *Revert to
    default*, which renamed it to the built-in's name — a copy the reconcile
    then collapsed into one (`B1063`)."""
    if (t.task_type or "") != "action" or t.action not in HOUSEKEEPING_DEFAULTS:
        return False
    from sqlalchemy.orm import object_session
    from src.task_scheduler import housekeeping_builtin_ids, housekeeping_default_names
    session = object_session(t)
    if session is None:
        return (t.name or "") in housekeeping_default_names(t.action)
    return t.id in housekeeping_builtin_ids(_housekeeping_rows(session, t.owner))


def _crew_zone(t: ScheduledTask):
    """`B1040`. The crew member's zone this task follows, asked of one row."""
    if not getattr(t, "crew_member_id", None):
        return None
    from sqlalchemy.orm import object_session
    from src.task_scheduler import followed_crew_zone
    session = object_session(t)
    return followed_crew_zone(session, t) if session is not None else None


def _task_to_dict(t: ScheduledTask, include_last_run_result: bool = False,
                  last_run=_ASK, workflow_id=_ASK, builtin=_ASK) -> dict:
    defs = HOUSEKEEPING_DEFAULTS.get(t.action) if t.action else None
    d = {
        "id": t.id,
        "name": _display_task_name(t),
        "prompt": t.prompt,
        "task_type": t.task_type or "llm",
        "action": t.action,
        "schedule": t.schedule,
        "scheduled_time": t.scheduled_time,
        "scheduled_day": t.scheduled_day,
        "scheduled_date": t.scheduled_date.isoformat() + "Z" if t.scheduled_date else None,
        "cron_expression": t.cron_expression,
        "trigger_type": t.trigger_type or "schedule",
        "trigger_event": t.trigger_event,
        "trigger_count": t.trigger_count,
        "trigger_counter": t.trigger_counter or 0,
        "next_run": t.next_run.isoformat() + "Z" if t.next_run else None,
        "last_run": t.last_run.isoformat() + "Z" if t.last_run else None,
        "status": t.status,
        "output_target": t.output_target,
        "session_id": t.session_id,
        "crew_member_id": getattr(t, "crew_member_id", None),
        # `P8-32`. On the wire so a surface can show them and so the agent's
        # own listing can. `getattr` with a default for the same reason the two
        # fields above use one: a row read through a model that predates the
        # column must not take a list endpoint down.
        "tz_name": getattr(t, "tz_name", None),
        # `B1040`. A crew-linked task with no zone of its own fires on its
        # crew member's (`_resolve_task_timezone`), and the form and the card
        # could not know it: `{tz_name, crew_member}`, or None.
        "crew_zone": _crew_zone(t),
        "max_retries": getattr(t, "max_retries", None),
        "timeout_seconds": getattr(t, "timeout_seconds", None),
        "networks": _task_networks(t),
        # `B675`. The last time a run of it asked to come back later, and
        # why — the deferred run's own row is deleted, so this is where it is
        # said. Cleared when a run next starts.
        "deferred_until": (t.deferred_until.isoformat() + "Z"
                           if getattr(t, "deferred_until", None) else None),
        "defer_reason": getattr(t, "defer_reason", None),
        "character_id": getattr(t, "character_id", None),
        "model": t.model,
        "endpoint_url": t.endpoint_url,
        "run_count": t.run_count or 0,
        "then_task_id": t.then_task_id,
        "else_task_id": getattr(t, "else_task_id", None),
        # `P8-26`. The successor projected as a single edge on read. The
        # column stays exactly where it is and keeps its name, so nothing that
        # reads `then_task_id` stops working; this is the same fact in the
        # shape a graph needs, derived once in `task_edges` rather than
        # re-derived by whatever draws it.
        "edges": task_edges(t),
        "notifications_enabled": bool(getattr(t, "notifications_enabled", True)),
        "webhook_token": t.webhook_token if (t.trigger_type or "schedule") == "webhook" else None,
        "created_at": t.created_at.isoformat() + "Z" if t.created_at else None,
        "updated_at": t.updated_at.isoformat() + "Z" if t.updated_at else None,
        # `P22-05`. The workflow this task starts (`task_type == "workflow"`),
        # so the Tasks window and the canvas can open its document; None for
        # every other task. An added key (`Law 1`), filled by one query for a
        # whole list (`list_tasks`) or looked up for one row.
        "workflow_id": _workflow_id_of(t) if workflow_id is _ASK else workflow_id,
    }
    # Built-in housekeeping tasks are flagged so the UI can mark them and
    # offer "revert to default" once altered. `B1493`: which rows those are is
    # the reconcile's answer (`housekeeping_builtin_ids`), not "has one of
    # their actions" — handed in by the list, asked here for one row.
    builtin = _is_builtin(t) if builtin is _ASK else bool(builtin)
    d["is_builtin"] = builtin
    if builtin and defs:
        default_names = {defs["name"], *set(defs.get("legacy_names") or [])}
        d["is_modified"] = (
            (t.name or "") not in default_names
            or (t.schedule or "") != (defs["schedule"] or "")
            or (t.scheduled_time or "") != (defs["scheduled_time"] or "")
            or (t.cron_expression or "") != (defs["cron_expression"] or "")
        )
    else:
        d["is_modified"] = False
    if include_last_run_result:
        # `B1054` / `B1043`. The newest REAL run — a dry run is never a last
        # run — handed in by the caller that listed many tasks in one query
        # (`latest_real_runs`), or asked for this one task. It was `t.runs[0]`:
        # every run of the task loaded through a lazy relationship, dry runs
        # included.
        if last_run is _ASK:
            from sqlalchemy.orm import object_session
            from src.task_scheduler import latest_real_runs
            session = object_session(t)
            last_run = latest_real_runs(session, [t.id]).get(t.id) if session else None
        if last_run is not None:
            d["last_run_status"] = last_run.status
            d["last_run_result"] = (last_run.result or last_run.error or "")[:500]
    return d


def _run_steps(r: TaskRun) -> list:
    """This run's step log, as a list.

    `P8-25`. The column is JSON text written by the scheduler. A row that
    predates the column, or one written before it was migrated in, reads as an
    empty list — "no step log recorded", which is what those runs are. A row
    holding something that is not a JSON list reads the same way rather than
    taking the whole Activity response down with it.
    """
    raw = getattr(r, "steps", None)
    if not raw:
        return []
    try:
        parsed = json.loads(raw)
    except (TypeError, ValueError):
        logger.debug("Run %s has an unreadable step log", getattr(r, "id", "?"))
        return []
    return parsed if isinstance(parsed, list) else []


def _run_node_count(steps: list) -> int:
    """`B1081`. How many of a workflow's steps a run reached — the distinct
    steps its log has a `kind: "node"` line for (a step that waited and then
    ended has two lines, and is one step)."""
    return len({str(s.get("node")) for s in steps
                if isinstance(s, dict) and s.get("kind") == "node" and s.get("node") is not None})


def _run_to_dict(r: TaskRun, *, is_workflow: bool = False) -> dict:
    steps = _run_steps(r)
    return {
        "id": r.id,
        "task_id": r.task_id,
        "started_at": r.started_at.isoformat() + "Z" if r.started_at else None,
        "finished_at": r.finished_at.isoformat() + "Z" if r.finished_at else None,
        "status": r.status,
        "result": r.result,
        "error": r.error,
        "model": r.model,
        # `P8-25`. What the run actually did, step by step. Written by the
        # scheduler and, until this, carried nowhere — the column existed, the
        # model declared it, and no response had ever contained it, so "fill it
        # and the shipped Activity view improves" could not have been true.
        # `step_count` is here so a list view can say "6 steps" without
        # shipping six step bodies per row.
        "steps": steps,
        "step_count": len(steps),
        # `B1081`. A workflow run's step log holds a line per step AND a
        # "Continued to …" between them, so `step_count` (the log's length)
        # read "3 steps" on a two-step workflow's run in Activity. A person
        # who built two steps counts two: `node_count` is that, for a
        # workflow's run, and None for any other run. `step_count` is still
        # the log's length (`Law 1`).
        "node_count": _run_node_count(steps) if is_workflow else None,
        # `B1852`. A workflow's *Test run* — started from the Workbench, run
        # while the workflow may be switched off, moving nothing about when it
        # runs. Read off the run's own log (`TEST_RUN_KEY` on its `trigger`
        # line, whose `detail` is "Test run"), so the Runs list can mark it.
        "test": is_test_run_log(steps),
        # `B1854`. The failed run this one retries from a step, or null —
        # read off its log (`RETRY_OF_KEY`), as `test` is.
        "retry_of": retry_of_log(steps),
    }


def _run_research_id(task: ScheduledTask) -> str:
    if (task.task_type or "llm") == "research" and task.session_id:
        return task.session_id
    return ""


def _resolve_run_endpoint(db, task: ScheduledTask, run: TaskRun) -> str:
    """Best-effort endpoint URL for reopening a task run in chat."""
    if getattr(task, "endpoint_url", None):
        return task.endpoint_url or ""

    try:
        if getattr(task, "session_id", None):
            from core.database import Session as DbSession
            sess = db.query(DbSession).filter(DbSession.id == task.session_id).first()
            if sess and sess.endpoint_url:
                return sess.endpoint_url or ""
    except Exception:
        pass

    model = (getattr(run, "model", None) or getattr(task, "model", None) or "").strip()
    if not model:
        return ""

    try:
        from core.database import ModelEndpoint
        from src.auth_helpers import owner_filter
        # `B1791`: only the endpoints the run could have used, the task
        # owner's own and the shared ones (the scheduler's scope), so this
        # owner's Activity row never carries another member's address.
        eps = owner_filter(
            db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True),
            ModelEndpoint, getattr(task, "owner", None) or None,
        ).all()
        for ep in eps:
            cached = []
            if ep.cached_models:
                try:
                    cached = json.loads(ep.cached_models) or []
                except Exception:
                    cached = []
            if model in cached:
                return ep.base_url or ""
    except Exception:
        pass
    return ""


def _tasks_gate(request: Request) -> None:
    """`B1191` (`D-2026-10-26-01` §5). The task data is the Tasks window's and
    the Workbench's Automations room's, so either switch opens it; a person
    with both off is refused in the Tasks door's words. The notifications poll
    stays open — a paused task's sentence reaches the person there — and the
    webhook trigger names nobody, so its task's owner is asked at run time.

    `B1488`: each door is open when its switch for everyone and its person's
    switch are both on (`refuse_unless` asks the two in that order), so Tasks
    off for everyone leaves the Automations room its data while the Workbench
    is on, and both off refuse everyone in the Tasks door's words."""
    from fastapi import HTTPException as _HTTPException
    from src.tool_privileges import refuse_unless
    if request.url.path.rstrip("/").endswith("/notifications"):
        return
    try:
        refuse_unless(request, "can_use_tasks")
    except _HTTPException as refused:
        try:
            refuse_unless(request, "can_use_workbench")
        except _HTTPException:
            raise refused


def setup_task_routes(task_scheduler) -> APIRouter:
    from fastapi import Depends as _Depends
    router = APIRouter(prefix="/api/tasks", tags=["tasks"], dependencies=[_Depends(_tasks_gate)])

    def _owner(request: Request):
        return get_current_user(request)

    async def _generate_task_name(prompt: str, owner: Optional[str] = None) -> str:
        """Use LLM to generate a short task name from the prompt."""
        try:
            from src.llm_core import llm_call_async
            from core.database import Session as DbSession
            db = SessionLocal()
            try:
                q = db.query(DbSession).filter(
                    DbSession.endpoint_url.isnot(None),
                    DbSession.model.isnot(None),
                )
                if owner:
                    q = q.filter(_owned(DbSession, owner))
                recent = q.order_by(DbSession.created_at.desc()).first()
                if not recent:
                    return prompt[:50].strip()
                url, model = recent.endpoint_url, recent.model
                headers = recent.headers or {}
            finally:
                db.close()

            result = await llm_call_async(
                url=url, model=model,
                messages=[
                    {"role": "system", "content": "Generate a short title (3-5 words, no quotes) for this scheduled task. Reply with ONLY the title, nothing else."},
                    {"role": "user", "content": prompt[:500]},
                ],
                thinking=False,   # upstream Odysseus e4cc8ef: 20 tokens hold no reasoning
                max_tokens=20,
                headers=headers,
                timeout=15,
            )
            title = result.strip().strip('"\'').strip()
            return title[:60] if title else prompt[:50].strip()
        except Exception:
            first = prompt.split('\n')[0].split('.')[0].strip()
            return first[:50] if first else "Untitled Task"

    @router.get("")
    def list_tasks(request: Request, status: Optional[str] = None,
                         include_last_run: bool = False):
        user = _owner(request)
        # `P23-07` (`PERF-M-18`): a list is a read. The built-ins are seeded at
        # startup and, for a person created since, by the scheduler's own loop
        # (`TaskScheduler._seed_defaults_for_new_owners`) — not here, where the
        # first open after an account was made wrote 11 rows and every open
        # re-ran the reconcile and committed.
        db = SessionLocal()
        try:
            q = db.query(ScheduledTask)
            if user:
                q = q.filter(ScheduledTask.owner == user)
            if status:
                q = q.filter(ScheduledTask.status == status)
            tasks = q.order_by(ScheduledTask.created_at.desc()).all()
            # `B1043`. Every listed task's last real run in one query, rather
            # than one lazy load of all of a task's runs per task.
            last_runs = {}
            if include_last_run:
                from src.task_scheduler import latest_real_runs
                last_runs = latest_real_runs(db, [t.id for t in tasks])
            # `P22-05`. Every listed workflow trigger's workflow, in one query
            # (none at all when the list holds no workflow).
            from src.workflow_store import workflow_ids_for
            workflow_ids = workflow_ids_for(
                db, [t.id for t in tasks if (t.task_type or "") == "workflow"])
            # `P8-26`. The graph document rides on the door that already lists
            # tasks, built from the SAME rows the list is built from — a second
            # endpoint would be a second query answering the same question, and
            # `check-unreachable.py` counts a route no page fetches.
            # `P24-06`. Which listed tasks are how a hired agent runs, in one
            # query — the card says whose they are.
            from src.agents.hires import labels_for_tasks
            agent_labels = labels_for_tasks(db, [t.id for t in tasks])
            # `B1493`. Which listed rows are a built-in, in one query.
            from src.task_scheduler import housekeeping_builtin_ids
            builtin_ids = housekeeping_builtin_ids(
                _housekeeping_rows(db, user) if user else _housekeeping_rows(db))
            return {
                "tasks": [{**_task_to_dict(t, include_last_run_result=include_last_run,
                                           last_run=last_runs.get(t.id),
                                           workflow_id=workflow_ids.get(t.id),
                                           builtin=t.id in builtin_ids),
                           "agent": agent_labels.get(t.id)}
                          for t in tasks],
                "graph": build_task_graph(tasks),
            }
        finally:
            db.close()

    @router.get("/onboarding")
    async def get_tasks_onboarding(request: Request):
        user = _owner(request)
        prefs = _load_for_user(user) or {}
        return {
            "opened": bool(prefs.get("tasks_opened")),
            "enabled": bool(prefs.get("tasks_enabled")),
        }

    @router.post("/onboarding")
    async def update_tasks_onboarding(request: Request, body: dict):
        user = _owner(request)
        prefs = _load_for_user(user) or {}
        prefs["tasks_opened"] = True
        enable = bool(body.get("enabled"))
        if enable:
            prefs["tasks_enabled"] = True
        _save_for_user(user, prefs)
        if user:
            await task_scheduler.ensure_defaults(user)

        def _db_work():
            resumed = 0
            if enable:
                db = SessionLocal()
                try:
                    tasks = db.query(ScheduledTask).filter(
                        ScheduledTask.owner == user,
                        ScheduledTask.task_type == "action",
                        ScheduledTask.action.in_(list(HOUSEKEEPING_DEFAULTS.keys())),
                    ).all()
                    for task in tasks:
                        defs = HOUSEKEEPING_DEFAULTS.get(task.action or "")
                        if defs and defs.get("ship_paused"):
                            continue
                        if task.status == "active":
                            continue
                        task.status = "active"
                        if (task.trigger_type or "schedule") == "schedule":
                            # `P8-32`. In the task's own zone. Resuming a
                            # crew-member-linked daily task used to place its next
                            # run in UTC.
                            task.next_run = compute_next_run(
                                task.schedule,
                                task.scheduled_time,
                                task.scheduled_day,
                                task.scheduled_date,
                                cron_expression=task.cron_expression,
                                tz_name=_task_tz(db, task=task),
                            )
                        resumed += 1
                    db.commit()
                finally:
                    db.close()
            return resumed
        # `B1223`: the housekeeping tasks are resumed off the event loop.
        resumed = await asyncio.to_thread(_db_work)
        return {"ok": True, "opened": True, "enabled": bool(prefs.get("tasks_enabled")), "resumed": resumed}

    # Actions that execute shell/SSH commands or cross into admin-only Forge
    # serving surfaces are restricted to admins: non-admin users cannot create
    # tasks with these action types via the API (review CRIT-C). The set is
    # `src.task_action_policy.ADMIN_ONLY_TASK_ACTIONS`; this module reaches it
    # through `_require_admin_for_task_action` for writes and through
    # `builtin_actions.build_action_palette` for the picker. `P8-22` removed the
    # local alias `_ADMIN_ONLY_ACTIONS`, whose one reader was the action
    # listing — it is filtered at the builder now, so the listing and the write
    # gate cannot come to different conclusions about the same action.

    def _is_admin(user: str | None) -> bool:
        return owner_has_admin_task_privileges(user)

    def _require_admin_for_task_action(user: str | None, task_type: str | None, action: str | None,
                                       *, output_target: str | None = None,
                                       db=None, task=None) -> None:
        # The CRUD gate deliberately records nothing: nothing ran and nothing
        # was scheduled, so there is no run to file. Only the message is shared
        # — it was the third hand-typed copy of the same sentence.
        if (task_type or "") == "workflow" and task is not None and db is not None:
            # `P22-05`. A workflow's start has no action of its own; the action
            # that needs an admin is one of its steps. `admin_only_action_of`
            # is the engine's one answer for a task's own action or any action
            # step in its document, so this door and the run refuse alike.
            found = admin_only_action_of(db, task)
            if found:
                note_gate("admin", _is_admin(user))   # `B2745`
                if not _is_admin(user):
                    raise HTTPException(403, admin_refusal_message(found))
            return
        if is_admin_only_task_action(task_type, action):
            note_gate("admin", _is_admin(user))   # `B2745`
            if not _is_admin(user):
                raise HTTPException(403, admin_refusal_message(action))
        if is_admin_only_delivery(output_target) and not _is_admin(user):
            raise HTTPException(403, admin_refusal_message(output_target))

    def _validate_then_task_id(db, then_task_id: Optional[str], user: Optional[str], current_task_id: Optional[str] = None) -> Optional[str]:
        target_id = (then_task_id or "").strip()
        if not target_id:
            return None
        if current_task_id and target_id == current_task_id:
            raise HTTPException(400, "Task cannot chain to itself")
        q = db.query(ScheduledTask).filter(ScheduledTask.id == target_id)
        if user:
            q = q.filter(ScheduledTask.owner == user)
        target = q.first()
        if not target:
            raise HTTPException(404, "Chained task not found")
        return target.id

    def _refuse_a_workflow_that_cannot_run(db, *, task_id: str, owner: Optional[str],
                                           name: Optional[str], action: Optional[str],
                                           then_task_id: Optional[str],
                                           else_task_id: Optional[str],
                                           user: Optional[str]) -> None:
        """400, naming the tasks, if these edges make a workflow the engine refuses.

        `P22-01`. `_validate_then_task_id` checks one edge's target — not
        itself, the caller's own — and nothing about where the edges lead, so
        *"if the backup fails run cleanup; when cleanup works run the backup"*
        saved cleanly and only a run could find out, by looping. This asks
        `validate_graph`, the function `_advance_chain` asks before it
        continues, over the caller's own tasks with this one's edges as they
        would be saved — so what Save refuses is exactly what a run would
        refuse, in the same words.

        Walked from where a change to this task's edges can matter
        (`chain_starts_through`) rather than over everything the person owns:
        an older defect somewhere else is not this save's to refuse, and the
        engine still says so in that run's step log.
        """
        from types import SimpleNamespace
        from src.task_scheduler import (
            chain_starts_through, describe_graph_refusal, load_chain_rows,
            validate_graph,
        )
        proposed = SimpleNamespace(id=task_id, owner=owner, name=name, action=action,
                                   then_task_id=then_task_id, else_task_id=else_task_id)
        q = db.query(ScheduledTask)
        if user:
            q = q.filter(ScheduledTask.owner == user)
        known = {row.id: row for row in q.all()}
        known[task_id] = proposed
        starts = chain_starts_through(list(known.values()), task_id)
        rows = load_chain_rows(db, starts, known=known)
        refusal = validate_graph(rows, starts=starts, owner=owner)
        if refusal is not None:
            names = {row.id: _display_task_name(row) for row in rows}
            raise HTTPException(400, describe_graph_refusal(refusal, names, first=task_id))

    def _task_tz(db, *, crew_member_id=None, tz_name=None, task=None):
        """The zone a task's wall-clock time means, before it exists as a row.

        `P8-32`. Calls the executor's own `_resolve_task_timezone` with a stand-in
        rather than re-deriving the order here — task's own zone, then its crew
        member's — because a second implementation of that order is a second
        answer to "when does this fire", and there were already three
        (`Law 14`).
        """
        from types import SimpleNamespace
        from src.task_scheduler import _resolve_task_timezone
        if task is None:
            task = SimpleNamespace(tz_name=tz_name, crew_member_id=crew_member_id)
        return _resolve_task_timezone(db, task)

    def _validate_execution_settings(req, user: Optional[str] = None) -> dict:
        """`tz_name`, `max_retries` and `timeout_seconds`, checked once.

        `P8-32`. Shared by create and edit so the two cannot drift, which is
        how `P15-08` was got round before it was closed on both: create hourly,
        then PUT `* * * * *`.

        A bad zone is refused rather than stored, because `compute_next_run`
        swallows the `ZoneInfo` lookup error and falls back to naive UTC — so a
        typo produces a task that runs every day at the wrong time with nothing
        anywhere saying so. `valid_timezone` is the one function that decides
        which zones exist, and the executor reads the same one (`Law 7`).
        """
        from src.task_scheduler import (
            MAX_TASK_RETRIES, MAX_TASK_TIMEOUT_SECONDS, MIN_TASK_TIMEOUT_SECONDS, valid_timezone,
        )
        out = {}
        if req.tz_name is not None:
            raw = (req.tz_name or "").strip()
            if not raw:
                out["tz_name"] = None          # explicit clear
            elif valid_timezone(raw) is None:
                raise HTTPException(
                    400, f"Not a timezone this machine knows: {raw!r}. Use an "
                         f"IANA name such as 'Australia/Sydney' or 'UTC'.")
            else:
                out["tz_name"] = raw
        if req.max_retries is not None:
            value = int(req.max_retries)
            if not 0 <= value <= MAX_TASK_RETRIES:
                raise HTTPException(400, f"max_retries must be between 0 and {MAX_TASK_RETRIES}")
            out["max_retries"] = value or None
        if req.timeout_seconds is not None:
            value = int(req.timeout_seconds)
            if value and not (MIN_TASK_TIMEOUT_SECONDS <= value <= MAX_TASK_TIMEOUT_SECONDS):
                raise HTTPException(
                    400, f"timeout_seconds must be 0 (no timeout) or between "
                         f"{MIN_TASK_TIMEOUT_SECONDS} and {MAX_TASK_TIMEOUT_SECONDS}")
            out["timeout_seconds"] = value or None
        if req.networks is not None:
            # `B1475`. Names the owner can see — the install's networks and
            # their own — checked by the module that enforces them (`Law 13`).
            from src.networks import check_scope
            names, problems = check_scope(req.networks, user)
            if problems:
                raise HTTPException(400, " ".join(problems))
            out["networks"] = json.dumps(names) if names else None
        return out

    def _validate_crew_member_id(db, crew_member_id: Optional[str], user: Optional[str]) -> Optional[str]:
        """Resolve an assignee crew member, scoped to the caller.

        Owner-scoped for the same reason `_validate_then_task_id` is: the
        executor loads this row and runs the task with the crew member's
        `personality` (its system prompt), `model`, `endpoint_url` and
        `enabled_tools`. An unscoped id would let any authenticated user run a
        task under another user's persona and read their prompt back out of
        the task's own session. Empty string clears the assignment.
        """
        target_id = (crew_member_id or "").strip()
        if not target_id:
            return None
        q = db.query(CrewMember).filter(CrewMember.id == target_id)
        if user:
            q = q.filter(CrewMember.owner == user)
        crew = q.first()
        if not crew:
            raise HTTPException(404, "Crew member not found")
        return crew.id

    @router.post("")
    async def create_task(request: Request, req: TaskCreate):
        user = _owner(request)

        # `P22-05`. `workflow` has a meaning now — the task that starts a
        # workflow document — and a task posted here with it would be a start
        # with no document. Refused before anything else is read.
        if req.task_type == "workflow":
            from src.workflow_store import WORKFLOW_MADE_IN_WORKBENCH
            raise HTTPException(400, WORKFLOW_MADE_IN_WORKBENCH)
        # `B1076`. Any other word was stored as given and ran as a Prompt task
        # with no prompt.
        from src.task_scheduler import task_type_problem
        problem = task_type_problem(req.task_type)
        if problem:
            raise HTTPException(400, problem)

        # Validate
        if req.task_type in ("llm", "research") and not req.prompt:
            raise HTTPException(400, "Prompt is required for LLM/research tasks")
        if req.task_type == "action" and not req.action:
            raise HTTPException(400, "Action name is required for action tasks")
        # Block shell-executing action types for non-admins. action_run_local
        # uses subprocess.run(shell=True) and ssh_command / run_script run
        # arbitrary commands.
        _require_admin_for_task_action(user, req.task_type, req.action,
                                       output_target=req.output_target)
        if req.trigger_type == "schedule" and not req.schedule:
            raise HTTPException(400, "Schedule is required for schedule-triggered tasks")
        if req.trigger_type == "schedule" and req.schedule == "cron" and not req.cron_expression:
            raise HTTPException(400, "Cron expression is required for cron schedule")
        if req.trigger_type == "schedule" and req.schedule == "cron" and req.cron_expression:
            try:
                from croniter import croniter
                croniter(req.cron_expression)
            except Exception:
                raise HTTPException(400, "Invalid cron expression")
            # `P15-08`. Syntax was the ONLY thing checked here, against a
            # free-text field: `* * * * *` validated clean — 1,440 runs a day,
            # each able to open a mailbox, walk the search providers and call a
            # model. The floor and its sentence live in `task_scheduler` so this
            # route and the update route below cannot drift apart about what is
            # allowed (`Law 13`).
            from src.task_scheduler import cron_floor_problem
            too_fast = cron_floor_problem(req.cron_expression)
            if too_fast:
                raise HTTPException(400, too_fast)
        if req.trigger_type == "event" and not req.trigger_event:
            raise HTTPException(400, "Event name is required for event-triggered tasks")
        # `P8-31`. Omitting the count used to be a 400. Nobody ever hit it,
        # because the form pre-filled 5 — so the number people got was a form
        # default nobody chose, in front of an API with no opinion, over a bus
        # that has always read a missing count as "every event". The default is
        # stated once, beside the bus that reads it, and it is 1.
        trigger_count = req.trigger_count
        if req.trigger_type == "event" and not trigger_count:
            trigger_count = DEFAULT_TRIGGER_COUNT

        # Auto-generate name
        name = req.name
        if not name:
            if req.task_type == "action":
                from src.builtin_actions import BUILTIN_ACTION_INFO
                name = BUILTIN_ACTION_INFO.get(req.action, req.action or "Action Task")
            elif req.prompt:
                name = await _generate_task_name(req.prompt, owner=user)
            else:
                name = "Untitled Task"

        # Compute next_run for schedule-triggered tasks
        next_run = None
        sched_date = None
        if req.trigger_type == "schedule":
            if req.schedule == "once" and req.scheduled_date:
                try:
                    sched_date = datetime.fromisoformat(req.scheduled_date.replace("Z", "+00:00")).replace(tzinfo=None)
                except ValueError:
                    raise HTTPException(400, "Invalid scheduled_date format")
        # `next_run` itself is computed inside the session below, because
        # `P8-32` needs the zone and the zone needs the crew member resolved.

        # Generate webhook token if needed
        webhook_token = None
        if req.trigger_type == "webhook":
            webhook_token = secrets.token_urlsafe(32)

        task_id = str(uuid.uuid4())

        def _db_work():
            nonlocal next_run
            db = SessionLocal()
            try:
                then_task_id = _validate_then_task_id(db, req.then_task_id, user)
                else_task_id = _validate_then_task_id(db, req.else_task_id, user)
                if then_task_id or else_task_id:
                    # `P22-01`. Nothing leads to a task that does not exist yet, so
                    # what this can find at create is a defect waiting downstream —
                    # a loop or an over-long chain this task would lead into.
                    _refuse_a_workflow_that_cannot_run(
                        db, task_id=task_id, owner=user, name=name, action=req.action,
                        then_task_id=then_task_id, else_task_id=else_task_id, user=user)
                crew_member_id = _validate_crew_member_id(db, req.crew_member_id, user)
                execution = _validate_execution_settings(req, user)
                # `P8-32`. In the task's own zone, from the moment it is created.
                # This call passed no `tz_name` at all, so a task linked to a crew
                # member in Sydney was created with a UTC `next_run` and only
                # started firing in Sydney time once its FIRST run recomputed it
                # through `_resolve_task_timezone`. The crew-member timezone this
                # row's premise says "already exists" was wired at **one** of the
                # six places that compute a next run, and the executor was the one.
                if req.trigger_type == "schedule":
                    next_run = compute_next_run(
                        req.schedule, req.scheduled_time,
                        req.scheduled_day, sched_date,
                        cron_expression=req.cron_expression,
                        tz_name=_task_tz(db, crew_member_id=crew_member_id,
                                         tz_name=execution.get("tz_name")),
                    )
                notifications_enabled = (
                    False if req.task_type == "action" and req.notifications_enabled is None
                    else bool(req.notifications_enabled) if req.notifications_enabled is not None
                    else True
                )
                # Validate chained task belongs to same owner
                if req.then_task_id:
                    chain_target = db.query(ScheduledTask).filter(
                        ScheduledTask.id == req.then_task_id
                    ).first()
                    if not chain_target:
                        raise HTTPException(400, "Chained task not found")
                    if chain_target.owner != user:
                        raise HTTPException(403, "Cannot chain to another user's task")
                task = ScheduledTask(
                    id=task_id,
                    owner=user,
                    name=name,
                    prompt=req.prompt,
                    task_type=req.task_type,
                    action=req.action,
                    schedule=req.schedule,
                    scheduled_time=req.scheduled_time,
                    scheduled_day=req.scheduled_day,
                    scheduled_date=sched_date,
                    cron_expression=req.cron_expression,
                    trigger_type=req.trigger_type,
                    trigger_event=req.trigger_event,
                    # Written down rather than left null: a null meant 1 at the bus
                    # and 5 in the form, and a field whose absence means two
                    # different things in two places is the ambiguity `Law 10` is
                    # about.
                    trigger_count=trigger_count,
                    trigger_counter=0,
                    next_run=next_run,
                    # `B1853`: a manual start is on with no next time, as an
                    # event's or a webhook's is.
                    status="active" if (req.trigger_type in ("event", "webhook", "manual")
                                        or next_run) else "completed",
                    output_target=req.output_target,
                    model=req.model or None,
                    endpoint_url=req.endpoint_url or None,
                    then_task_id=then_task_id,
                    else_task_id=else_task_id,
                    webhook_token=webhook_token,
                    notifications_enabled=notifications_enabled,
                    character_id=(req.character_id or None),
                    crew_member_id=crew_member_id,
                    **execution,
                )
                db.add(task)
                db.commit()
                db.refresh(task)
                return _task_to_dict(task)
            finally:
                db.close()
        # `B1223`: the task is checked and written off the event loop.
        return await asyncio.to_thread(_db_work)

    @router.get("/notifications")
    async def get_notifications(request: Request):
        """Return and clear pending task-run notifications for the
        current user. Anonymous callers get nothing (prevents
        cross-tenant drain — see review CRIT-B)."""
        user = _owner(request)
        if not user:
            return {"notifications": []}
        notes = task_scheduler.pop_notifications(owner=user)
        return {"notifications": notes}

    @router.get("/waiting")
    def list_waiting_questions(request: Request):
        """`B1102`. Every plain Prompt task of this person's whose run waits for
        a yes now — re-offered on page load as a workflow's are
        (`static/js/workflowApprovalNotice.js`), because the notification queue
        says a thing once and a person may not have been looking."""
        from src.task_scheduler import plain_waiting_list
        db = SessionLocal()
        try:
            return {"waiting": plain_waiting_list(db, _owner(request))}
        finally:
            db.close()

    @router.post("/{task_id}/runs/{run_id}/answer")
    async def answer_task_question(request: Request, task_id: str, run_id: str,
                                   body: QuestionAnswer):
        """`B1102` — a plain Prompt task's parked run, answered by the person
        whose task it is. The workflow door's order and its one core
        (`TaskScheduler.answer_question`, `Law 14`):

          0. a person's only (`request_is_a_person`, `B1926`): a token or the
             assistant's loopback is a 403, and nothing is read or consumed;
          1. `approve` (a chat's scope) is a 400 — there is no chat to remember
             it in; anything but `approve_task` or `deny` is a 400;
          2. owner-scoped: anyone else's task, or a workflow's, is a 404 and
             nothing is consumed;
          3. the run must be this task's and `waiting`, and its record must wait
             on exactly this card (409 otherwise);
          4. the core: the store's owner and session, the claim, `consume(...,
             allow_continuation=False)` — Allow runs the sealed action ONCE.
        """
        from src.task_scheduler import (
            PLAIN_TASK_NODE, QuestionRefused, _resolve_task_timezone,
        )
        from src.workflow_runs import WAITING_APPROVAL, waiting_of
        from src.workflow_store import (
            ANSWER_DECISIONS, NO_CHAT_TO_REMEMBER, ONLY_A_PERSON_ANSWERS_A_STEP,
        )
        from core.database import TaskRunNode

        # `B1870`. The workflow door's first question, asked here too: not a
        # bearer token, not the assistant's loopback — nothing is read or
        # consumed for them.
        if not request_is_a_person(request):
            raise HTTPException(403, ONLY_A_PERSON_ANSWERS_A_STEP)
        decision = (body.decision or "").strip().lower()
        if decision == "approve":
            raise HTTPException(400, NO_CHAT_TO_REMEMBER)
        if decision not in ANSWER_DECISIONS:
            raise HTTPException(400, "decision must be approve_task (Allow once) or deny.")
        approval_id = (body.approval_id or "").strip()
        user = _owner(request)

        def _db_work():
            db = SessionLocal()
            try:
                task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
                if task is None or (task.task_type or "llm") != "llm":
                    raise HTTPException(404, "No such question.")
                # `B2675`: someone else's run is answered only for a fix on a
                # group's host this person may fix; checked once its card is read.
                shared = bool(user) and task.owner != user
                run = db.query(TaskRun).filter(TaskRun.id == run_id,
                                               TaskRun.task_id == task.id).first()
                if run is None:
                    raise HTTPException(404, "No such run of this task.")
                if run.status != "waiting":
                    raise HTTPException(409, "This run is not waiting for an answer any more.")
                rec = (db.query(TaskRunNode)
                       .filter(TaskRunNode.run_id == run.id, TaskRunNode.node_id == PLAIN_TASK_NODE,
                               TaskRunNode.status == "waiting").first())
                waiting = waiting_of(rec) if rec is not None else None
                if shared:
                    from src import hosts as _H
                    from src.tool_execution import _owner_is_admin
                    summary = ((waiting or {}).get("card") or {}).get("summary")
                    if not _H.may_answer_fix(summary, task.owner, user,
                                             admin=bool(_owner_is_admin(user))):
                        raise HTTPException(404, "No such question.")
                    asked["shared_by"] = task.owner
                if (not waiting or waiting.get("kind") != WAITING_APPROVAL
                        or waiting.get("approval_id") != approval_id):
                    raise HTTPException(409, "This run is not waiting on this question any more.")
                if waiting.get("held_by"):
                    # `B1173`. A workflow's *Run task* step ran this task and asks
                    # this question itself; answered here, the workflow would wait
                    # on a card nobody can answer any more.
                    raise HTTPException(409, (
                        f"The workflow “{waiting.get('held_by_name') or '?'}” ran this task "
                        f"and is asking this question — answer it there."))
                owner, tz_name = task.owner, _resolve_task_timezone(db, task)
                session = waiting.get("session_id") or ""
                # `B1111`, as the workflow's door reads it (`integrate-g`).
                tool = waiting.get("tool_label") or waiting.get("tool") or "the action"
                asked.update(waiting)
            finally:
                db.close()
            return owner, session, tool, tz_name
        # `B1223`: the question is looked up off the event loop; the answer is the scheduler's, on the loop.
        asked: dict = {}                 # what the card waited on, for Apollo's record below
        owner, session, tool, tz_name = await asyncio.to_thread(_db_work)
        try:
            outcome, verdict = await task_scheduler.answer_question(
                task_id=task_id, run_id=run_id, node_id=PLAIN_TASK_NODE, item=None,
                approval_id=approval_id, decision=decision, owner=owner, session=session,
                tool=tool, who=user or owner or "you", tz_name=tz_name,
                busy="The task is busy for a moment. Answer again.")
        except QuestionRefused as refused:
            raise HTTPException(refused.status, refused.sentence)
        if outcome in ("resumed", "denied") and asked.get("shared_by"):
            # `B2675`. A group member answered a fix on someone else's run:
            # who, for whose run, in the access audit.
            from src.events import record_access_audit
            summary = (asked.get("card") or {}).get("summary") or {}
            await asyncio.to_thread(
                record_access_audit, "host_fix_answered", actor=user, subject=asked["shared_by"],
                detail={"host": summary.get("host"), "decision": decision, "task_id": task_id,
                        "run_id": run_id})
        if outcome in ("resumed", "denied") and not asked.get("shared_by"):
            # Apollo's trust per kind of work (phase 4): a person's answer to a
            # lead's card is the record "just do it" is earned on.
            def _record_trust():
                from src.apollo import trust as _trust
                tdb = SessionLocal()
                try:
                    _trust.record(tdb, owner, task_id, decision, tool, waiting=asked)
                    tdb.commit()
                except Exception as err:   # the answer stands either way
                    tdb.rollback()
                    logger.warning("Apollo trust not recorded for %s: %s", task_id, err)
                finally:
                    tdb.close()
            await asyncio.to_thread(_record_trust)
        return {"ok": True, "outcome": outcome, "sentence": verdict.sentence}

    @router.post("/{task_id}/clear-cache")
    def clear_task_cache(request: Request, task_id: str):
        """Clear derived cache for one built-in task."""
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            action = task.action or ""
        finally:
            db.close()

        cache_tables = {
            "summarize_emails": ("email_summaries",),
            "draft_email_replies": ("email_ai_replies",),
            "email_auto_translate": ("email_translations",),
            "extract_email_events": ("email_calendar_extractions",),
            "learn_sender_signatures": ("sender_signatures",),
            "check_email_urgency": ("email_tags", "email_urgency_alerts"),
        }
        tables = cache_tables.get(action)
        if not tables:
            raise HTTPException(400, "This task has no clearable cache")

        import sqlite3
        from pathlib import Path
        from routes.email_helpers import SCHEDULED_DB, OWNER_SCOPED_EMAIL_CACHE_TABLES, _email_cache_owner_clause

        cleared = {}
        conn = sqlite3.connect(SCHEDULED_DB)
        try:
            for table in tables:
                try:
                    if table == "email_tags" and user:
                        before = conn.execute(
                            "SELECT COUNT(*) FROM email_tags WHERE owner = ? OR owner = ''",
                            (user,),
                        ).fetchone()[0]
                        conn.execute("DELETE FROM email_tags WHERE owner = ? OR owner = ''", (user,))
                    elif table in OWNER_SCOPED_EMAIL_CACHE_TABLES and user:
                        owner_clause, owner_params = _email_cache_owner_clause(user)
                        before = conn.execute(
                            f"SELECT COUNT(*) FROM {table} WHERE {owner_clause}",
                            owner_params,
                        ).fetchone()[0]
                        conn.execute(f"DELETE FROM {table} WHERE {owner_clause}", owner_params)
                    else:
                        before = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                        conn.execute(f"DELETE FROM {table}")
                    cleared[table] = int(before or 0)
                except sqlite3.OperationalError:
                    cleared[table] = 0
            conn.commit()
        finally:
            conn.close()

        removed_files = 0
        if action == "check_email_urgency":
            cache_dir = Path(EMAIL_URGENCY_CACHE_DIR)
            if cache_dir.exists():
                for child in cache_dir.glob("*.json"):
                    try:
                        child.unlink()
                        removed_files += 1
                    except Exception:
                        pass
            owner_slug = "".join(c if (c.isalnum() or c in "-_.@") else "_" for c in (user or "default"))
            for state_path in [Path(DATA_DIR) / f"email_urgency_state_{owner_slug}.json"]:
                try:
                    if state_path.exists():
                        state_path.unlink()
                        removed_files += 1
                except Exception:
                    pass

        return {"ok": True, "action": action, "cleared": cleared, "files": removed_files}

    @router.get("/{task_id}")
    def get_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            return _task_to_dict(task)
        finally:
            db.close()

    def _refuse_an_agents_task(db, task) -> None:
        """`P24-04`. A task a hire compiled to is changed through its hire, or
        the hire and its tasks would be two answers to when the agent runs
        (`Law 7`). *Run now* and *Stop* stay here: they change nothing."""
        from src.agents.hires import hire_for_task, task_belongs_to_agent
        hire = hire_for_task(db, task.id)
        if hire is not None:
            raise HTTPException(409, task_belongs_to_agent(task.name, hire.name))

    @router.put("/{task_id}")
    def update_task(request: Request, task_id: str, req: TaskUpdate):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            _refuse_an_agents_task(db, task)

            # `P22-05`. A workflow's start stays one, and is called what its
            # workflow is called (the document's name is the one fact; a save
            # in the Workbench sets both). Anything else a start has — when it
            # runs, its retries, time limit, notifications, a chain after it —
            # is edited here, as for any task.
            from src import workflow_store
            if (task.task_type or "") == "workflow":
                wf = workflow_store.workflow_for_task(db, task.id)
                wf_name = wf.name if wf is not None else task.name
                if req.task_type is not None and req.task_type != "workflow":
                    raise HTTPException(400, workflow_store.trigger_type_is_fixed(task.name, wf_name))
                if req.name is not None and req.name != task.name:
                    raise HTTPException(
                        400, workflow_store.trigger_is_renamed_with_its_workflow(task.name, wf_name))
            elif req.task_type == "workflow":
                raise HTTPException(400, workflow_store.WORKFLOW_MADE_IN_WORKBENCH)
            elif req.task_type is not None and req.task_type != (task.task_type or "llm"):
                # `B1076`. As on create: one of the kinds a task can be. (A row
                # already stored with another word is not refused for keeping it.)
                from src.task_scheduler import task_type_problem
                problem = task_type_problem(req.task_type)
                if problem:
                    raise HTTPException(400, problem)

            next_task_type = req.task_type if req.task_type is not None else task.task_type
            next_action = req.action if req.action is not None else task.action
            next_target = req.output_target if req.output_target is not None else task.output_target
            _require_admin_for_task_action(user, next_task_type, next_action,
                                           output_target=next_target, db=db, task=task)

            if req.name is not None:
                task.name = req.name
            if req.prompt is not None:
                task.prompt = req.prompt
            if req.task_type is not None:
                task.task_type = req.task_type
            if req.action is not None:
                task.action = req.action
            if req.output_target is not None:
                task.output_target = req.output_target
            if req.model is not None:
                task.model = req.model or None
            if req.endpoint_url is not None:
                task.endpoint_url = req.endpoint_url or None
            if req.trigger_type is not None:
                # Generate webhook token when switching to webhook trigger
                if req.trigger_type == "webhook" and not task.webhook_token:
                    task.webhook_token = secrets.token_urlsafe(32)
                task.trigger_type = req.trigger_type
                from src.task_scheduler import is_manual_trigger
                if is_manual_trigger(task):
                    # `B1853`. Never due: the next time a schedule left on the
                    # row goes with it. Its schedule's fields stay, so switching
                    # back to a schedule finds them.
                    task.next_run = None
            if req.trigger_event is not None:
                task.trigger_event = req.trigger_event
            if req.trigger_count is not None:
                task.trigger_count = req.trigger_count
            edges_before = (task.then_task_id, task.else_task_id)
            if req.then_task_id is not None:
                task.then_task_id = _validate_then_task_id(db, req.then_task_id, user, current_task_id=task.id)
            if req.else_task_id is not None:
                task.else_task_id = _validate_then_task_id(db, req.else_task_id, user, current_task_id=task.id)
            if (task.then_task_id, task.else_task_id) != edges_before:
                # `P22-01`. Only when this save moves an edge: an edit that
                # renames a task in an older broken chain is not refused for
                # the chain, which it did not change. Raising here leaves the
                # row unsaved — `finally` closes the session uncommitted.
                _refuse_a_workflow_that_cannot_run(
                    db, task_id=task.id, owner=task.owner, name=task.name,
                    action=task.action, then_task_id=task.then_task_id,
                    else_task_id=task.else_task_id, user=user)
            if req.notifications_enabled is not None:
                task.notifications_enabled = bool(req.notifications_enabled)
            if req.character_id is not None:
                # Empty string clears the persona; non-empty stores the id.
                task.character_id = req.character_id or None
            if req.crew_member_id is not None:
                # Empty string clears the assignment; non-empty must resolve to
                # a crew member this caller owns.
                task.crew_member_id = _validate_crew_member_id(db, req.crew_member_id, user)
            # `P8-32`. Same validator as create, so an edit is not the way round
            # it — which is exactly how `P15-08`'s cron floor was got round
            # before both doors were closed.
            for field, value in _validate_execution_settings(req, user).items():
                setattr(task, field, value)
            if req.cron_expression is not None:
                if req.cron_expression:
                    try:
                        from croniter import croniter
                        croniter(req.cron_expression)
                    except Exception:
                        raise HTTPException(400, "Invalid cron expression")
                    # `P15-08`. The same floor as create. An edit was the way
                    # round it: create hourly, then PUT `* * * * *`.
                    from src.task_scheduler import cron_floor_problem
                    too_fast = cron_floor_problem(req.cron_expression)
                    if too_fast:
                        raise HTTPException(400, too_fast)
                task.cron_expression = req.cron_expression or None

            # Recompute next_run if schedule changed
            schedule_changed = False
            if req.schedule is not None:
                task.schedule = req.schedule
                schedule_changed = True
            if req.scheduled_time is not None:
                task.scheduled_time = req.scheduled_time
                schedule_changed = True
            if req.scheduled_day is not None:
                task.scheduled_day = req.scheduled_day
                schedule_changed = True
            if req.scheduled_date is not None:
                try:
                    task.scheduled_date = datetime.fromisoformat(
                        req.scheduled_date.replace("Z", "+00:00")
                    ).replace(tzinfo=None)
                except ValueError:
                    raise HTTPException(400, "Invalid scheduled_date format")
                schedule_changed = True

            if req.cron_expression is not None:
                schedule_changed = True

            if schedule_changed and task.status == "active" and (task.trigger_type or "schedule") == "schedule":
                # `P8-32`. In the task's own zone — including one just set on
                # this same request, because the loop above has already applied
                # it to the row this reads.
                task.next_run = compute_next_run(
                    task.schedule, task.scheduled_time,
                    task.scheduled_day, task.scheduled_date,
                    cron_expression=task.cron_expression,
                    tz_name=_task_tz(db, task=task),
                )

            db.commit()
            db.refresh(task)
            return _task_to_dict(task)
        finally:
            db.close()

    @router.delete("/{task_id}")
    def delete_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            _refuse_an_agents_task(db, task)
            if (task.task_type or "") == "workflow":
                # `P22-05`. Deleting the start alone would leave its document
                # with nothing to run it. The workflow's own DELETE takes both.
                from src import workflow_store
                wf = workflow_store.workflow_for_task(db, task.id)
                if wf is not None:
                    raise HTTPException(
                        400, workflow_store.trigger_is_deleted_with_its_workflow(task.name, wf.name))
            # Cascade: cookbook_serve tasks may have a linked calendar
            # event (created via the "Create event in calendar" toggle
            # in the schedule modal). If so, delete the calendar event
            # too so the calendar doesn't end up holding a phantom event
            # for a task that no longer exists.
            _maybe_cascade_calendar_event(task)
            db.delete(task)
            db.commit()
            return {"ok": True}
        finally:
            db.close()

    @router.post("/{task_id}/pause")
    def pause_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            _refuse_an_agents_task(db, task)
            task.status = "paused"
            db.commit()
            return {"ok": True, "status": "paused"}
        finally:
            db.close()

    @router.post("/{task_id}/resume")
    def resume_task(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            _refuse_an_agents_task(db, task)
            _require_admin_for_task_action(user, task.task_type, task.action,
                                           output_target=task.output_target, db=db, task=task)
            if (task.task_type or "") == "workflow":
                # `P22-06`. Resuming a workflow's start is switching it on, by
                # the one rule: its document is checked first, and the chain it
                # was made from is paused so the two do not both run. Resumed
                # here without that, a converted workflow and its chain would
                # both run from the Tasks window's Resume.
                from src import workflow_store
                wf = workflow_store.workflow_for_task(db, task.id)
                if wf is not None:
                    try:
                        chain_paused, notes = workflow_store.switch_workflow(
                            db, wf, task, on=True, name_of=_display_task_name)
                    except workflow_store.WorkflowRefused as refused:
                        raise HTTPException(refused.status, refused.sentence) from None
                    return {"ok": True, "status": task.status,
                            "next_run": task.next_run.isoformat() + "Z" if task.next_run else None,
                            "chain_paused": chain_paused, "notes": notes}
            task.status = "active"
            if (task.trigger_type or "schedule") == "schedule":
                # `P8-32`. In the task's own zone.
                task.next_run = compute_next_run(
                    task.schedule, task.scheduled_time,
                    task.scheduled_day, task.scheduled_date,
                    cron_expression=task.cron_expression,
                    tz_name=_task_tz(db, task=task),
                )
            elif (task.trigger_type or "schedule") == "manual":
                task.next_run = None             # `B1853`: on, and never due
            db.commit()
            return {"ok": True, "status": "active", "next_run": task.next_run.isoformat() + "Z" if task.next_run else None}
        finally:
            db.close()

    @router.post("/{task_id}/revert")
    def revert_task(request: Request, task_id: str):
        """Reset a built-in (housekeeping) task to its default config."""
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            defs = HOUSEKEEPING_DEFAULTS.get(task.action) if task.action else None
            if not defs:
                raise HTTPException(400, "Not a built-in task")
            if not _is_builtin(task):
                # `B1493`. A task a person made with a housekeeping action has
                # no default to go back to; "reverting" it renamed it to the
                # built-in's name, and the reconcile then collapsed the two.
                raise HTTPException(400, (
                    f"“{task.name}” is a task you made, not the built-in "
                    f"“{defs['name']}”, so it has no default to go back to."))
            task.name = defs["name"]
            task.schedule = defs["schedule"]
            task.scheduled_time = defs["scheduled_time"]
            task.scheduled_day = None
            task.scheduled_date = None
            task.cron_expression = defs["cron_expression"]
            task.trigger_type = defs.get("trigger_type", "schedule")
            task.trigger_event = defs.get("trigger_event")
            task.trigger_count = defs.get("trigger_count")
            task.trigger_counter = 0
            task.prompt = None
            task.model = None
            task.endpoint_url = None
            task.status = "paused" if defs.get("ship_paused") else "active"
            task.next_run = None
            if task.trigger_type == "schedule":
                # `P8-32`. The built-in's SCHEDULE comes back to its default;
                # the zone the owner runs in is not part of that default and
                # stays where it is.
                task.next_run = compute_next_run(
                    defs["schedule"], defs["scheduled_time"], None, None,
                    cron_expression=defs["cron_expression"],
                    tz_name=_task_tz(db, task=task),
                )
            db.commit()
            db.refresh(task)
            return {"ok": True, "task": _task_to_dict(task)}
        finally:
            db.close()

    @router.post("/{task_id}/run")
    async def run_task_now(request: Request, task_id: str, force: bool = False,
                           dry: bool = False, chain: bool = False):
        """Run this task now. `dry=true` plans it instead of running it.

        `P8-33`. A query parameter on the route that already exists, not a new
        one. Two reasons and both are load-bearing: a dry run and a real run
        are the same act with the same permissions and the same 409, so a
        second route would be a second place to keep the owner check and the
        admin gate in step (`Law 14`); and `check-unreachable` is at **90 of
        90** (measured 2026-09-19), so a new route with no `static/` caller
        fails the gate — and `static/` belongs to another agent this wave.

        `P22-04`. `chain=true` (with `dry=true`) also plans every task this one
        leads to, along either edge, each once, breadth first, as `chain` on
        the reply — the head through its recorded dry run, the rest planned
        and recorded nowhere (`src.task_scheduler.plan_dry_chain`). A chain
        `validate_graph` refuses is answered 400 with its sentence, as a save
        is, before anything is written. Without it the reply is what it was.
        """
        if chain and not dry:
            raise HTTPException(
                400, "chain=true goes with dry=true: a real run already "
                     "continues along its chain.")
        user = _owner(request)
        chain_rows = None

        def _check():
            nonlocal chain_rows
            db = SessionLocal()
            try:
                task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
                if not task:
                    raise HTTPException(404, "Task not found")
                if user and task.owner != user:
                    raise HTTPException(403, "Access denied")
                # Unconditional, and a dry run is no exception: answering "you may
                # not run this" only on the real path would turn the dry path into
                # a way to read an admin-only task's configuration.
                _require_admin_for_task_action(user, task.task_type, task.action,
                                               output_target=task.output_target, db=db, task=task)
                is_workflow = (task.task_type or "") == "workflow"
                if chain:
                    # `P22-04`. The rule the engine asks before it continues from
                    # this task (`P22-01`), asked here before the head's dry run is
                    # recorded, so a refusal writes nothing.
                    from src.task_scheduler import chain_dry_run_rows, describe_graph_refusal
                    chain_rows, refusal = chain_dry_run_rows(db, task)
                    if refusal is not None:
                        names = {row.id: _display_task_name(row) for row in chain_rows}
                        raise HTTPException(
                            400, describe_graph_refusal(refusal, names, first=task.id))
            finally:
                db.close()
            return task, is_workflow
        # `B1223`: the task is checked off the event loop; the run is the scheduler's, on the loop.
        task, is_workflow = await asyncio.to_thread(_check)
        # `B1047`. A person pressed this, so the run waits only for a chat
        # reply in progress and is not stopped by the page they pressed it on;
        # background work keeps the idle gate (`src.interactive_gate.STARTED_BY`).
        from src.interactive_gate import STARTED_BY_PERSON
        # `B1866`. A real run's id is chosen here, so the reply can name the
        # run it started and a page can open it at once (`run_task_now`
        # writes its `queued` row under this id before it is spawned). A dry
        # run answers with its own (`P22-04`, below).
        run_id = None if dry else str(uuid.uuid4())
        started = await task_scheduler.run_task_now(
            task_id, force=force, dry=dry, started_by=STARTED_BY_PERSON, run_id=run_id)
        if not started:
            # `B674` / `P22-11`. A workflow whose run is parked says which run
            # and what it waits for — the `skipped` row's own sentence.
            raise HTTPException(409, task_scheduler.in_flight_sentence(task_id)
                                or "Task is already running")
        if dry:
            out = {"ok": True, "dry": True,
                   "message": "Dry run — planned, nothing executed"}
            # `P22-04`. The scheduler awaits a dry run and answers with the run
            # that holds the plan, so the plan is on the reply instead of one
            # history fetch away — in the shape `GET /{task_id}/runs` serves
            # (`_run_to_dict`), so whatever draws a run draws this one (`Law 7`).
            if isinstance(started, str):
                def _read_plan():
                    db = SessionLocal()
                    try:
                        run = db.query(TaskRun).filter(TaskRun.id == started).first()
                        out["run_id"] = started
                        out["run"] = (_run_to_dict(run, is_workflow=is_workflow)
                                      if run is not None else None)
                        if is_workflow:
                            # `P22-05`. A workflow's plan is per step, in that run's
                            # dry node records — read back here in the shape of
                            # wave B's `chain` entries (design § 5), so the canvas
                            # draws a document's plan as it draws a chain's.
                            from src.workflow_store import dry_plan_nodes
                            out["nodes"] = dry_plan_nodes(db, started)
                    finally:
                        db.close()
                # `B1223`: the dry run's record is read off the event loop.
                await asyncio.to_thread(_read_plan)
            if chain:
                from src.task_scheduler import DRY_RUN_HEADLINE, plan_dry_chain
                head_run = out.get("run") or {}
                planned = (head_run.get("result") or "").startswith(DRY_RUN_HEADLINE)
                out["chain"] = plan_dry_chain(
                    task, chain_rows,
                    head_steps=head_run.get("steps") or [],
                    head_declined=None if planned else (
                        head_run.get("error") or head_run.get("result")
                        or "The dry run left no record."),
                    name_of=_display_task_name,
                )
            return out
        # `B1866`: `run_id` is added; every key that was here still is.
        return {"ok": True, "dry": False,
                "message": "Task triggered" + (" in parallel" if force else ""),
                "run_id": run_id}

    @router.post("/{task_id}/stop")
    async def stop_task_now(request: Request, task_id: str):
        user = _owner(request)

        def _check():
            db = SessionLocal()
            try:
                task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
                if not task:
                    raise HTTPException(404, "Task not found")
                if user and task.owner != user:
                    raise HTTPException(403, "Access denied")
            finally:
                db.close()
        # `B1223`: the task is checked off the event loop.
        await asyncio.to_thread(_check)
        stopped = await task_scheduler.stop_task(task_id)
        if not stopped:
            raise HTTPException(404, "Task is not running")
        return {"ok": True, "message": "Task stopped"}

    @router.get("/runs/recent")
    def list_recent_runs(request: Request, limit: int = 50, max_result_chars: int = 6000):
        """Recent task runs across ALL tasks for this owner. Drives the Activity view."""
        user = _owner(request)
        limit = max(1, min(limit, 200))
        max_result_chars = max(500, min(max_result_chars, 20000))
        db = SessionLocal()
        try:
            q = db.query(TaskRun, ScheduledTask).join(
                ScheduledTask, TaskRun.task_id == ScheduledTask.id
            )
            if user:
                # Strict owner scope — was previously OR'ing in `owner IS NULL`
                # rows for "legacy single-user" back-compat, but that leaks any
                # legacy/migrated task's full result text to every authenticated
                # user. _migrate_assign_legacy_owner runs on startup to claim
                # legacy rows for the admin, so the OR-NULL path is no longer
                # needed for any sane deploy.
                q = q.filter(ScheduledTask.owner == user)
            # Pull a little extra before de-duping. When auth is bypassed on a
            # local browser session, legacy/default tasks from multiple owners
            # can be visible together; the built-in urgent-email scanner then
            # produces several identical "no email accounts configured" rows in
            # the same minute. Keep the task records intact, but collapse those
            # duplicate Activity rows for display.
            rows = q.order_by(TaskRun.started_at.desc()).limit(limit * 3).all()
            deduped = []
            seen_urgency_rows = set()
            for r, t in rows:
                if (t.action or "") == "check_email_urgency":
                    ts = r.started_at.replace(second=0, microsecond=0) if r.started_at else None
                    text = (r.result or r.error or "").strip()
                    key = (ts, r.status or "", text)
                    if key in seen_urgency_rows:
                        continue
                    seen_urgency_rows.add(key)
                deduped.append((r, t))
                if len(deduped) >= limit:
                    break

            def _clip_run(r: TaskRun, t: ScheduledTask) -> dict:
                d = _run_to_dict(r, is_workflow=(t.task_type or "") == "workflow")
                for key in ("result", "error"):
                    val = d.get(key)
                    if isinstance(val, str) and len(val) > max_result_chars:
                        d[key] = val[:max_result_chars].rstrip() + "\n\n[Activity preview truncated]"
                # `P8-25`. The step log is a per-run detail, and this endpoint
                # returns up to 200 runs at once — 200 logs of up to 200 steps
                # is a response measured in megabytes for a list that shows one
                # line per row. `step_count` survives so the list can say how
                # many there were; the log itself comes from
                # `GET /api/tasks/{task_id}/runs`, which returns one task's
                # history and is where a person goes to read it.
                d["steps"] = []
                return d

            return {
                "has_more": len(rows) > len(deduped),
                "runs": [
                    {
                        **_clip_run(r, t),
                        "task_name": _display_task_name(t),
                        "task_type": t.task_type or "llm",
                        "action": t.action,
                        # Model + endpoint the task ran on, so the Activity
                        # view's "Open in chat" can reuse the same model.
                        "model": r.model or t.model or "",
                        "endpoint_url": _resolve_run_endpoint(db, t, r),
                        "session_id": t.session_id or "",
                        "research_id": _run_research_id(t),
                        # Where the task delivered its result — the Activity tab
                        # uses this to filter notification rows in/out.
                        "output_target": t.output_target or "session",
                    }
                    for r, t in deduped
                ]
            }
        finally:
            db.close()

    @router.get("/{task_id}/runs")
    def list_runs(request: Request, task_id: str, limit: int = 20, offset: int = 0):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            runs = db.query(TaskRun).filter(TaskRun.task_id == task_id)\
                .order_by(TaskRun.started_at.desc())\
                .offset(offset).limit(limit).all()
            total = db.query(TaskRun).filter(TaskRun.task_id == task_id).count()
            is_workflow = (task.task_type or "") == "workflow"
            return {"runs": [_run_to_dict(r, is_workflow=is_workflow) for r in runs],
                    "total": total}
        finally:
            db.close()

    def _output_targets(*, include_mcp: bool) -> list:
        """The delivery targets a task can send its result to.

        Lifted out of the route body by `P8-22` so the palette's three answers
        come from three builders rather than three route bodies. The selection
        rule below is unchanged.
        """
        targets = [
            {"value": "session", "label": "Chat", "description": "Save the result to a chat"},
            {"value": "notification", "label": "Notification", "description": "Push a browser notification with the result (also saved to a chat)"},
            {"value": "email", "label": "Email me", "description": "Send result through your configured SMTP account"},
        ]
        # Only include tools whose NAME clearly indicates an outbound delivery
        # action — match by verb in the tool name, not by any mention of "email"
        # in the description (which falsely picked up search_email, list_email,
        # etc.). Also exclude read/search/list tools whose names happen to start
        # with a delivery verb.
        _DELIVERY_VERBS = ("send", "notify", "post", "publish", "draft", "dispatch", "deliver")
        _NON_DELIVERY = (
            "search", "list", "get", "find", "read", "fetch", "view",
            "tag", "label", "move", "archive", "delete", "mark", "schedule",
        )
        try:
            from src.tool_utils import get_mcp_manager
            # Only an admin's result goes out through the operator's servers
            # (`task_action_policy.is_admin_only_delivery`).
            mcp = get_mcp_manager() if include_mcp else None
            if mcp:
                for tool in mcp.get_all_tools():
                    name_lower = tool.get("name", "").lower()
                    if any(x in name_lower for x in _NON_DELIVERY):
                        continue
                    if not any(v in name_lower for v in _DELIVERY_VERBS):
                        continue
                    targets.append({
                        "value": tool["qualified_name"],
                        "label": f"{tool['server_name']} → {tool['name']}",
                        "description": tool.get("description", ""),
                    })
        except Exception:
            # An MCP server that cannot be reached contributes no delivery
            # targets. The three built-ins above are always offered, so the
            # picker is never empty and the failure costs reach, not usability.
            pass
        return targets

    @router.get("/meta/output-targets")
    async def list_output_targets(request: Request):
        """List available output targets — only delivery/send tools, not all MCP tools."""
        return {"targets": _output_targets(include_mcp=_is_admin(_owner(request)))}

    @router.get("/meta/actions")
    async def list_actions(request: Request):
        """The node palette's actions: every built-in this user may schedule,
        with everything needed to place and draw it.

        `P8-22`. This used to iterate `BUILTIN_ACTION_INFO` directly, and that
        map had fallen two entries behind the dispatch map — so `run_local` and
        `cookbook_serve` ran perfectly well and this endpoint, the only one
        that says what exists, never offered either of them. It reads the one
        registry now.

        `category`, `icon` and `model_backed` used to be held in
        `static/js/tasks.js` instead, which meant a new action needed an edit on
        the far side of the wire before it could be drawn, and `model_backed`
        was a second list of a fact the scheduler already holds. They ship from
        here.

        The response gained keys and lost none: a caller reading `name` and
        `description` off `actions` is unaffected (`Law 1`).
        """
        from src.builtin_actions import ACTION_CATEGORY_ORDER, build_action_palette
        return {
            "actions": build_action_palette(
                include_admin_only=_is_admin(_owner(request))),
            "categories": list(ACTION_CATEGORY_ORDER),
            # `B614`. A fact about triggers, so it is `/meta/events`' now and
            # the task form reads it there; kept here for anything that read
            # it from this door (`Law 1`). The same constant, not a copy.
            "default_trigger_count": DEFAULT_TRIGGER_COUNT,
        }

    @router.get("/meta/events")
    async def list_events(request: Request):
        """The node palette's events — `src.event_bus.EVENT_CATALOGUE`.

        `P8-30`. This was one of two written-out copies of the event list, the
        other being the `manage_tasks` tool schema, with five more loose
        spellings in the housekeeping defaults. Between them they all missed
        `document_updated`, which production fires, so no task could trigger on
        a document being edited.
        """
        _owner(request)
        # `B614`. The count an event trigger fires on when nobody says rides
        # here, beside the events it is about. It shipped on `/meta/actions`
        # only, so the form's event branch fetched the whole action palette
        # for this one number — on a Prompt task, which has no action at all.
        return {"events": [dict(entry) for entry in EVENT_CATALOGUE],
                "default_trigger_count": DEFAULT_TRIGGER_COUNT}

    @router.get("/meta/limits")
    async def list_limits(request: Request):
        """`B1039`. The numbers every task form states — a run's time limit's
        bounds, the most retries, and how they are spaced — from the
        scheduler's own constants (`src.task_scheduler.task_limits`). The form
        wrote them out as copies (30 s, 24 h, 10) and could say only "about
        twice as long as the one before", because the backoff's first gap and
        its cap were on no wire. Its own door, not `/meta/actions` or
        `/meta/events`: these are about every task, whatever runs it and
        whatever starts it (`B614`)."""
        _owner(request)
        from src.task_scheduler import task_limits
        return task_limits()

    # `P8-23`. Which request headers a webhook payload carries.
    #
    # An allowlist and not a copy of the headers, because everything a proxy
    # adds is either the caller's credential or the machine's own plumbing, and
    # the payload ends up in a model prompt and in a row somebody reads. These
    # five are how a sender says what it sent and who it says it is —
    # `X-GitHub-Event`, `X-Hub-Signature` and their kin are deliberately NOT
    # here: a signature in a prompt is a secret in a prompt.
    _WEBHOOK_HEADERS = ("content-type", "user-agent", "x-request-id",
                        "x-event-name", "x-webhook-event")
    # How much of the body is read at all. `build_trigger` caps the whole
    # envelope at `trigger_payload_max_chars` and `trigger_as_text` caps each
    # field and the whole block on the way to the model, so this is the
    # outermost of three and exists to stop a megabyte being decoded before
    # any of them apply.
    #
    # `B1861`. It was `TRIGGER_FIELD_MAX_CHARS * 4` — 8,000 characters — when
    # `build_trigger` clipped every field to 2,000: a JSON body between the
    # two was parsed and then flattened, and one over 8,000 was cut here and
    # not parsed at all. Now it is HALF the envelope's cap, read per request so
    # a changed setting applies at once, because the envelope keeps the body
    # twice — as text (`body`) and parsed (`json`). Where the two copies
    # together are over the cap, the text copy is the one cut
    # (`event_bus._fit_envelope` cuts text first), so the parsed one — the
    # copy a step refers to — has the whole cap to itself.
    def _webhook_body_max() -> int:
        return trigger_payload_max_chars() // 2

    async def _webhook_payload(request) -> dict:
        """Everything the caller sent that a task can be told about.

        The route had NO request parameter at all until 2026-09-18 — body,
        query and headers were read by nobody, which made this a doorbell: it
        could say a POST had happened and never what was in it.

        Parsed where it parses (`json` becomes `json`, so a task can be told
        `data.json.issue.title` without re-parsing a string) and kept as text
        where it does not, rather than refusing a body this route has never
        had an opinion about.
        """
        raw = b""
        try:
            raw = await request.body()
        except Exception:
            logger.debug("Webhook body could not be read", exc_info=True)
        text = ""
        if raw:
            try:
                text = raw.decode("utf-8", errors="replace")
            except Exception:
                text = ""
        body_max = _webhook_body_max()
        if len(text) > body_max:
            text = text[:body_max].rstrip() + "\u2026"
        payload: Dict[str, Any] = {}
        if text:
            payload["body"] = text
            try:
                parsed = json.loads(text)
            except (ValueError, TypeError):
                parsed = None
            if isinstance(parsed, (dict, list)):
                payload["json"] = parsed
        try:
            query = dict(request.query_params)
        except Exception:
            query = {}
        if query:
            payload["query"] = {
                k: (v[:TRIGGER_FIELD_MAX_CHARS] if isinstance(v, str) else v)
                for k, v in list(query.items())[:20]
            }
        try:
            headers = {
                name: request.headers.get(name)
                for name in _WEBHOOK_HEADERS
                if request.headers.get(name)
            }
        except Exception:
            headers = {}
        if headers:
            payload["headers"] = headers
        return payload

    @router.post("/{task_id}/webhook/{token}")
    async def webhook_trigger(task_id: str, token: str, request: Request):
        """Unauthenticated endpoint — the token IS the auth.

        `FORBIDDEN.md` Part 1 pins the URL SHAPE — `/{task_id}/webhook/{token}`
        — and it is unchanged. `request` is a parameter FastAPI fills from the
        connection; it adds no path segment, no query requirement and no header
        requirement, so every caller that worked before works unchanged and a
        caller that sends nothing still rings the doorbell.

        It goes AFTER the two path parameters rather than before them, which is
        not the house style elsewhere in this file and is deliberate here: the
        positional order matches the URL, and three tests call this handler
        directly as `webhook_trigger(task_id, token)`. FastAPI resolves
        `request` by type and not by position, so the order costs nothing.
        """

        def _check():
            db = SessionLocal()
            try:
                task = db.query(ScheduledTask).filter(
                    ScheduledTask.id == task_id,
                    ScheduledTask.webhook_token == token,
                    ScheduledTask.status == "active",
                ).first()
                if not task:
                    raise HTTPException(404, "Not found")
                # The admin-only action this trigger would run: the task's own,
                # or — `P22-05` — a workflow's Action step or a Run task step's
                # target. `admin_only_action_of` is the engine's one answer, asked
                # here as the scheduler asks it before a run, and the refusal is
                # filed under that action's name (`record_admin_refusal(action=)`),
                # so it reads as the run's own refusal would (one question for
                # every task since the wave C merge; the route asked a plain
                # task's action itself until then).
                found = admin_only_action_of(db, task)
                if found and not owner_has_admin_task_privileges(task.owner):
                    # This used to pause the task and write no run row, so the only
                    # trace was a 403 handed to whoever POSTed the webhook — not the
                    # owner, who just found a paused task. Same rule as the
                    # scheduler's, now the same recording (Law 13).
                    raise HTTPException(403, record_admin_refusal(db, task, action=found))
            finally:
                db.close()
        # `B1223`: the token and the task are checked off the event loop; the run is the scheduler's, on the loop.
        await asyncio.to_thread(_check)
        trigger = build_trigger(
            TRIGGER_SOURCE_WEBHOOK, TRIGGER_SOURCE_WEBHOOK,
            await _webhook_payload(request),
            # The four a webhook hands its task — the event bus's one list,
            # which `node_input_shape` reads for a workflow's first step too.
            fields=WEBHOOK_PAYLOAD_FIELDS,
        )
        # `B1866`. The caller is told which run its call started — the id the
        # `queued` row is written under before the run is spawned — so a
        # sender that keeps it can match its call to the run in the Runs list.
        # It names a run of the caller's own making and nothing else; the token
        # is still the only key (`Law 17`: whoever holds the address already
        # starts runs with it).
        run_id = str(uuid.uuid4())
        started = await task_scheduler.run_task_now(task_id, trigger=trigger, run_id=run_id)
        if not started:
            # `B674` / `P22-11`. The 409 stays; for a workflow whose run is
            # parked it says which run and what it waits for.
            raise HTTPException(409, task_scheduler.in_flight_sentence(task_id)
                                or "Task is already running")
        return {"ok": True, "message": "Task triggered via webhook", "run_id": run_id}

    @router.post("/{task_id}/webhook-regenerate")
    def regenerate_webhook(request: Request, task_id: str):
        user = _owner(request)
        db = SessionLocal()
        try:
            task = db.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()
            if not task:
                raise HTTPException(404, "Task not found")
            if user and task.owner != user:
                raise HTTPException(403, "Access denied")
            task.webhook_token = secrets.token_urlsafe(32)
            db.commit()
            return {"ok": True, "webhook_token": task.webhook_token}
        finally:
            db.close()

    # --- PARSE NATURAL LANGUAGE → TASK DRAFT (AI) ---
    @router.post("/parse")
    async def parse_task(request: Request) -> Dict[str, Any]:
        """Turn a free-form description ("every weekday at 7am research the top
        AI news and summarize it") into a structured task draft the frontend
        can pre-fill the form with. Returns a draft only — the user reviews and
        saves it, so a misread schedule never goes live unreviewed.

        `P22-19` (`SLICE-EF-DESIGN` § 1.3). The model call is
        `workflow_assist.ask_for_json` — the utility model, else the default,
        owner-scoped, no tools — which the Workbench's drafter and *Test this
        step*'s example writer ask too; it was copied here and in the example
        writer until then (`Law 7`). This door still drafts ONE task and
        writes nothing; a workflow is drafted at `POST /api/workflows
        {describe}`, so a door named "parse" never creates anything (`Law 10`)."""
        from src import workflow_assist
        import re as _re
        from datetime import datetime as _dt

        body = await request.json()
        desc = (body.get("description") or "").strip()
        if not desc:
            return {"success": False, "message": "Nothing to parse"}
        user = _owner(request)

        now = _dt.now()
        # Give the model the current date/time + weekday so relative phrasing
        # ("tomorrow", "every Monday", "in an hour") resolves correctly.
        ctx = now.strftime("%Y-%m-%d %H:%M (%A)")
        sys = (
            "You convert a user's description of a recurring or one-off task into "
            "STRICT JSON for a task scheduler. The current local date/time is "
            f"{ctx}. Output ONLY a JSON object, no prose, no markdown fences.\n\n"
            "Schema (omit fields you can't infer):\n"
            "{\n"
            '  "task_type": "llm" | "research",  // "research" if it asks to research/investigate/find out; else "llm"\n'
            '  "name": "short 3-6 word title",\n'
            '  "prompt": "the instruction the AI should run on schedule (or the research question)",\n'
            '  "schedule": "daily" | "weekly" | "monthly" | "once" | "cron",\n'
            '  "scheduled_time": "HH:MM",        // 24h LOCAL time\n'
            '  "scheduled_day": 0,               // weekly: 0=Mon..6=Sun; monthly: 1..31\n'
            '  "scheduled_date": "YYYY-MM-DDTHH:MM",  // only for "once"\n'
            '  "cron_expression": "m h dom mon dow",  // only if schedule is "cron"\n'
            '  "output_target": "session" | "email" | "notification",  // use email when the user asks to email the result\n'
            '  "steps": 1  // how many separate things it asks for, one after another (check X, then do Y: 2)\n'
            "}\n\n"
            "Rules: default schedule to 'daily' if a time is given without a frequency. "
            "Default scheduled_time to '09:00' if none is stated. For 'every weekday' "
            "use cron '0 H * * 1-5'. Keep the prompt actionable and self-contained."
        )
        try:
            try:
                draft, why = await workflow_assist.ask_for_json(
                    user, [{"role": "system", "content": sys},
                           {"role": "user", "content": desc[:1000]}],
                    max_tokens=400, temperature=0.2, timeout=45)
            except workflow_assist.NoModelSetUp:
                return {"success": False, "message": "No model endpoint configured"}
            if why is not None:
                return {"success": False, "message": why.sentence}
            # Whitelist + light validation so the frontend gets clean fields.
            out: Dict[str, Any] = {}
            if draft.get("task_type") in ("llm", "research"):
                out["task_type"] = draft["task_type"]
            else:
                out["task_type"] = "llm"
            for k in ("name", "prompt", "cron_expression", "scheduled_date"):
                if isinstance(draft.get(k), str) and draft[k].strip():
                    out[k] = draft[k].strip()
            if draft.get("schedule") in ("daily", "weekly", "monthly", "once", "cron"):
                out["schedule"] = draft["schedule"]
            else:
                out["schedule"] = "daily"
            st = draft.get("scheduled_time")
            if isinstance(st, str) and _re.match(r"^\d{1,2}:\d{2}$", st.strip()):
                out["scheduled_time"] = st.strip()
            if isinstance(draft.get("scheduled_day"), int):
                out["scheduled_day"] = draft["scheduled_day"]
            if draft.get("output_target") in ("session", "email", "notification"):
                out["output_target"] = draft["output_target"]
            out["trigger_type"] = "schedule"
            # `B1210`, the owner's call (`D-2026-10-26-01` §12): both drafters
            # stay, and this one says when the work is several things in a row,
            # which a workflow runs step by step and a task runs as one prompt.
            steps = draft.get("steps")
            if isinstance(steps, int) and not isinstance(steps, bool) and steps >= 2:
                out["several_steps"] = True
            if not out.get("prompt"):
                return {"success": False, "message": "Could not extract a task instruction"}
            return {"success": True, "draft": out}
        except Exception as e:
            logger.error(f"parse_task failed: {e}")
            return {"success": False, "message": str(e)}

    return router
