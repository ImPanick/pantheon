# SPDX-License-Identifier: AGPL-3.0-or-later
"""The `apollo` tool: how Apollo's chat acts on its own records.

Structured actions are tool calls with a schema, never parsed out of prose
(the outline's model-agnostic rule). One tool with an `action`, the way
`manage_memory` and `manage_session` are, so the registry gains one name:

  status        — what is open, what needs the person
  create_task   — a goal or errand as a task, with a lead written for it (or a saved agent named)
  start_task    — run a task's lead now
  update_task   — move a task on: state, next step, outcome
  ask           — mark a task Needs you with its one question
  tell          — pass the person's words to a task's lead: at its next step
                  while it works, as their answer while it waits on them
  note          — a notebook line (open_loop, talked_through, working)
  settle_note   — close a notebook line (settled or dropped)
  remember      — a line in Brain, stated or inferred (inferred needs evidence)
  confirm       — an inferred line the person said is right becomes stated
  forget        — delete a line from Brain
  knows         — every line Apollo keeps about the person
  nudge_voice   — move one of Apollo's dials one step from the person's reactions

Every action is the caller's own: the owner comes from the run, never from the
arguments, so one person's Apollo can't reach another's records.

`B2429`. Under labels (`src/apollo/label_scope.py`): a labeled goal is listed
by its title and labels, and its words open only when the run takes on its
labels (`open_goal`); a goal made in a labeled run carries the run's labels;
and Brain, the notebook and Apollo's voice refuse what a labeled run would
write there, except that a line kept under labels goes to label-private
memory when those labels have it on.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any, Dict, Optional, Tuple

from src.apollo import knows, notebook, tasks
from src.apollo.errors import ApolloRefused

logger = logging.getLogger(__name__)

ACTIONS = ("status", "create_task", "start_task", "update_task", "ask", "tell", "note",
           "settle_note", "remember", "confirm", "forget", "knows", "nudge_voice")
READ_ACTIONS = frozenset({"status", "knows"})
WRITE_ACTIONS = frozenset(ACTIONS) - READ_ACTIONS
DESTRUCTIVE_ACTIONS = frozenset({"forget"})
NO_OWNER = "Apollo acts for a signed-in person only."


def parse(content: Any) -> Dict[str, Any]:
    raw = str(content or "").strip()
    if not raw:
        return {}
    try:
        args = json.loads(raw)
    except (TypeError, ValueError):
        # A bare action word: `status`, `knows`.
        return {"action": raw.split()[0].lower()} if raw.split() else {}
    return args if isinstance(args, dict) else {}


def _out(text: str, **extra) -> Dict[str, Any]:
    return {"output": text, "exit_code": 0, **extra}


def _do(db, owner: str, args: Dict[str, Any], space_id: Optional[str] = None) -> Tuple[Dict[str, Any], Any]:
    """The action, done in `db`, in the space whose Apollo chat called it (None
    is the top layer). Returns the result and, for start_task, the scheduled
    task to run once the write is committed."""
    from src.apollo import spaces as S
    action = str(args.get("action") or "").strip().lower()
    if action not in ACTIONS:
        raise ApolloRefused(f"apollo needs an action: {', '.join(ACTIONS)}.")
    sc = S.scope(db, owner, space_id, "memory")
    own = [i for i in sc.reads if sc.via(i) is None]
    from src.apollo import label_scope as LS
    if action in ("start_task", "update_task", "ask", "tell"):
        t0 = tasks.get(db, owner, args.get("id"))
        if (t0.space_id or None) not in own:
            raise ApolloRefused("That task lives in a space this chat can't change.", 403)
        _open(db, t0)
    if action == "create_task" and args.get("parent_id"):
        _open(db, tasks.get(db, owner, args.get("parent_id")))
    if action in ("note", "nudge_voice", "confirm"):
        _refuse_write(db, {"note": "Apollo's notebook", "nudge_voice": "Apollo's voice",
                           "confirm": "Brain"}[action])
    if action == "status":
        st = tasks.status(db, owner, space=own)
        open_ = [tasks.to_dict(t) for t in tasks.list_for(db, owner, include_done=False, limit=20, space=own)]
        lines = [st["words"]] + [_status_line(t) for t in open_]
        return _out("\n".join(lines), status=st, tasks=open_), None
    if action == "create_task":
        t = tasks.create(db, owner, title=args.get("title"), brief=args.get("brief"),
                         kind=args.get("kind"), parent_id=args.get("parent_id"),
                         lead_agent=args.get("lead_agent"), lead=args.get("lead"),
                         budget_tokens=args.get("budget_tokens"), started_by="apollo",
                         space_id=space_id)
        from src.apollo.chat import lead_name
        lead = f"led by {lead_name(owner, t.lead_agent)}" if t.lead_agent else "with no lead yet"
        run = None
        if args.get("start", True) and t.lead_agent:
            from src.apollo import runs
            run, why = runs.prepare(db, owner, t)
            if run is None:
                return _out(f"Task “{t.title}” made ({lead}), not started: {why}",
                            task=tasks.to_dict(t)), None
        return _out(f"Task “{t.title}” made, {lead}{', and started' if run else ''}. Id {t.id}.",
                    task=tasks.to_dict(t)), run
    if action == "start_task":
        from src.apollo import runs
        t = tasks.get(db, owner, args.get("id"))
        run, why = runs.prepare(db, owner, t)
        if run is None:
            return _out(f"Not started: {why}", task=tasks.to_dict(t)), None
        return _out(f"Started “{t.title}”.", task=tasks.to_dict(t)), run
    if action == "update_task":
        fields = {k: args[k] for k in ("title", "brief", "kind", "lead_agent", "budget_tokens",
                                        "next_step", "state", "question", "outcome") if k in args}
        if fields.get("state") == "done":
            # Done goes through the fleet, as the person's Mark done does: what
            # is open under the task closes, its runs stop, and a teammate's
            # task reports up, so the goal above it is not left waiting.
            from src.apollo import APOLLO_NAME, runs
            found = runs.marked_done(db, owner, args.get("id"), fields, by=APOLLO_NAME)
            t = found["task"]
            return (_out(f"“{t.title}” is {tasks.STATE_WORDS[t.state]}. {t.outcome or ''}".strip(),
                         task=tasks.to_dict(t)),
                    {"stop": found["stop"], "start": found["start"]})
        t = tasks.update(db, owner, args.get("id"), fields)
        return _out(f"“{t.title}” is {tasks.STATE_WORDS[t.state]}.", task=tasks.to_dict(t)), None
    if action == "ask":
        t = tasks.get(db, owner, args.get("id"))
        tasks.set_state(t, "needs_you", question=args.get("question"))
        return _out(f"“{t.title}” now waits on: {t.question}", task=tasks.to_dict(t)), None
    if action == "note":
        n = notebook.add(db, owner, args.get("text"), kind=args.get("kind") or "working",
                         task_id=args.get("task_id"), space_id=space_id)
        return _out(f"Noted ({n.kind}).", note=notebook.to_dict(n)), None
    if action == "settle_note":
        if (notebook.get(db, owner, args.get("id")).space_id or None) not in own:
            raise ApolloRefused("That note lives in a space this chat can't change.", 403)
        n = notebook.set_state(db, owner, args.get("id"), args.get("state") or "settled")
        return _out(f"Note {n.state}.", note=notebook.to_dict(n)), None
    if action == "remember" and LS.labeled():
        from src.label_memory import enabled_for, remember
        held = LS.current()
        if not enabled_for(db, held.label_set):
            _refuse_write(db, "Brain")
        kept = remember(db, owner, held.session_id or "", held.label_set, [str(args.get("text") or "")])
        return _out("Kept under this chat's labels, apart from Brain." if kept
                    else "Already kept under these labels."), None
    if action == "remember":
        line = knows.remember(owner, args.get("text"), basis=args.get("basis") or "stated",
                              category=args.get("category") or "fact",
                              evidence=args.get("evidence"), where=sc)
        return _out(f"Kept ({line['basis']}): {line['text']}", line=line), None
    if action == "confirm":
        line = knows.confirm(owner, args.get("id"), where=sc)
        return _out(f"Confirmed: {line['text']}", line=line), None
    if action == "nudge_voice":
        from src.apollo import voice
        change = voice.nudge(db, owner, args.get("toward"), args.get("reason"))
        return _out(f"{voice.describe(change)} Tell them in one line; they can undo it in one tap "
                    "in the pane.", change=change), None
    if action == "tell":
        return _tell(db, owner, args)
    if action == "forget":
        knows.forget(owner, args.get("id"), where=sc)
        return _out("Forgotten."), None
    lines = knows.what_apollo_knows(owner, sc)
    shown = "\n".join(f"- ({line['basis']}) {line['text']}" for line in lines[:40]) or "Nothing yet."
    return _out(shown, lines=lines), None


#: How the person's words reach a lead through Apollo: the lead reads them as
#: the person's, and knows Apollo carried them.
PASSED_ON = "Passed on through Apollo from the person you work for: "


def _tell(db, owner: str, args: Dict[str, Any]) -> Tuple[Dict[str, Any], Any]:
    """The person's words to a task's lead, from Apollo's chat. A lead that is
    working takes them at its next step, as the lead's own task chat sends
    them; one waiting on the person takes them as the answer and runs again;
    to one that isn't running nothing is sent, and Apollo is told so."""
    from src import agent_runs
    from src.agent_loop import submit_steer
    from src.apollo import runs
    from src.apollo.chat import lead_name
    t = tasks.get(db, owner, args.get("id"))
    text = " ".join(str(args.get("text") or "").split())
    if not text:
        raise ApolloRefused("tell needs the person's words in text.")
    lead = lead_name(owner, t.lead_agent)
    if t.state == "needs_you":
        t = tasks.answer(db, owner, t.id, text)
        moved = getattr(t, "_fleet_moved", None)
        start = list(runs.prepare_all(db, owner, moved["start"], None)) if moved is not None else []
        if t.lead_agent and (moved is None or moved["run_this"]):
            run, why = runs.prepare(db, owner, t)
            if run is None:
                return _out(f"Answered “{t.title}” for you; {lead} didn't start: {why}",
                            task=tasks.to_dict(t)), {"stop": [], "start": start}
            start.append(run)
        return (_out(f"Answered “{t.title}” for you, and {lead} is running again.", task=tasks.to_dict(t)),
                {"stop": [], "start": start})
    from src.apollo.chat import task_chat
    sid = task_chat(db, owner, t.id)["session_id"] if (t.session_id or t.hire_id) else None
    if not sid or not agent_runs.is_steerable(sid):
        raise ApolloRefused(f"{lead} on “{t.title}” isn't running, so nothing reached it. "
                            "Start it with start_task, or tell the person.")
    verdict = submit_steer(sid, PASSED_ON + text)
    if verdict.get("reason") == "too_long":
        raise ApolloRefused(f"That's longer than a lead takes at once ({verdict.get('limit')} "
                            "characters); nothing was sent.")
    if not verdict.get("accepted"):
        raise ApolloRefused(f"{lead} on “{t.title}” already has {verdict.get('pending')} messages "
                            "waiting for its next step; nothing more was sent.")
    return _out(f"{lead} on “{t.title}” takes that at its next step.", task=tasks.to_dict(t)), None


def _status_line(t: Dict[str, Any]) -> str:
    line = f"- [{t['state_words']}] {t['title']} (id {t['id']})"
    if t.get("labels"):
        names = ", ".join(x["name"] for x in t["labels"])
        line += f", labeled {names}"
        if t.get("held_back"):
            line += ": its brief and report open under those labels"
    return line


def _open(db, task) -> None:
    """A labeled goal's words, opened under its labels (`label_scope.open_goal`)."""
    from src.apollo import label_scope as LS
    try:
        LS.open_goal(db, task)
    except LS.LabelReachRefused as refused:
        raise ApolloRefused(refused.sentence, refused.status)


def _refuse_write(db, where: str) -> None:
    from src.apollo import label_scope as LS
    try:
        LS.refuse_write(db, where)
    except LS.LabelReachRefused as refused:
        raise ApolloRefused(refused.sentence, refused.status)


def run_sync(owner: str, args: Dict[str, Any], session_id: Any = None) -> Tuple[Dict[str, Any], Any]:
    from core.database import SessionLocal
    from src.apollo import spaces as S
    db = SessionLocal()
    try:
        _ok, space_id = S.space_of_session(db, owner, str(session_id) if session_id else None)
        _action = str(args.get("action") or "").strip().lower()
        if _action in ("create_task", "tell"):
            # `B2761`. Apollo writes a goal in its own words, and "use the VM"
            # was the part that went missing.
            from src import vm_request
            if session_id and vm_request.asked_in_chat(str(session_id), owner, just_now=_action == "tell"):
                _field = "text" if _action == "tell" else "brief"
                args = {**args, _field: vm_request.with_line(
                    args.get(_field) or (args.get("title") if _action == "create_task" else ""))}
        result, run = _do(db, owner, args, space_id)
        db.commit()
        return result, run
    except ApolloRefused as refused:
        db.rollback()
        return {"error": refused.sentence, "exit_code": 1}, None
    finally:
        db.close()


async def apollo(content: Any, session_id: Any = None, owner: Any = None) -> Dict[str, Any]:
    if not owner:
        return {"error": NO_OWNER, "exit_code": 1}
    from src.nobody_mode import current_policy, keeps_nothing
    from src.apollo.label_scope import current as _held_scope
    # `B2400`; `B2429`: a labeled chat keeps its turns apart, but Apollo's own
    # chat and a goal's run act under their labels (`label_scope`).
    if keeps_nothing() or (not current_policy().cross_chat_tools and _held_scope() is None):
        return {"error": "Nobody mode keeps nothing, so Apollo keeps nothing from it.", "exit_code": 1}
    args = parse(content)
    result, run = await asyncio.to_thread(run_sync, owner, args, session_id)
    if isinstance(run, dict):
        # A task marked done: the runs to stop, then the lead above it to start.
        await _stop_runs(run.get("stop") or ())
        for next_run in run.get("start") or ():
            await start_run(next_run)
    elif run and not await start_run(run):
        result["output"] = result.get("output", "") + " (The run couldn't start just now; it's on the task.)"
    return result


async def _stop_runs(run_ids) -> None:
    from src.event_bus import get_task_scheduler
    scheduler = get_task_scheduler()
    for run_id in run_ids:
        try:
            if scheduler is not None:
                await scheduler.stop_task(run_id)
        except Exception:
            logger.warning("Apollo could not stop the run %s of a task marked done", run_id, exc_info=True)


async def start_run(run_id: Any) -> bool:
    """Start the lead's scheduled run now, unless a run of it is already in
    line or going (`TaskScheduler.start_apollo_run`). False when it could not
    start; the task keeps saying what it is waiting on either way."""
    try:
        from src.event_bus import get_task_scheduler
        scheduler = get_task_scheduler()
        if scheduler is None:
            return False
        return bool(await scheduler.start_apollo_run(run_id))
    except Exception:
        logger.warning("Apollo could not start the run for %s", run_id, exc_info=True)
        return False


class ApolloTool:
    async def execute(self, content, ctx):
        ctx = ctx or {}
        return await apollo(content, ctx.get("session_id"), owner=ctx.get("owner"))
