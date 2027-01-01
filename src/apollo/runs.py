# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal's work, run by its lead agent, and its one line back.

Settled calls 3, 6 and 8: the work runs as a hire of the lead agent from the
roster, so every run is a `ScheduledTask` run (the run log, retries, one run at
a time, the install's agent-run limit) and never a second scheduler. The hire
is a `trial` (its schedule off), made once per task and reused by later runs.

Two hooks in the engine read this module:

  * `src.agents.runtime.plan_for_task` asks `apollo_plan_parts` for a hire that
    belongs to an Apollo task: the lead is told it is doing the goal Apollo
    handed it, the way its runbook works, and gets the brief;
  * `TaskScheduler` calls `report_landed` after a run's report is kept: the
    run's tokens are charged to the goal's budget when the model is API-billed,
    the task moves to Done (or Needs you, with the one question, when the run
    did not deliver), and Apollo's chat gets one line.

A goal over its budget on a paid model does not start; it asks instead.
"""

from __future__ import annotations

from src.owner_ids import owned as _owned  # `B2551`: account id first
import logging
import re
import uuid
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Tuple

from src import empty_replies
from src.apollo import budget as B
from src.apollo import tasks as T
from src.apollo import verdict as V
from src.apollo.errors import ApolloRefused

logger = logging.getLogger(__name__)

APOLLO_TASK_PROMPT = "Do the goal Apollo handed you, now, and finish with your report."
NAME_MAX = 60
FILLABLE = ("text", "long_text", "list", "choice", "boolean", "number", "time")


def _first_line(text: str, limit: int = 240) -> str:
    for raw in str(text or "").splitlines():
        line = raw.strip().lstrip("#-*• ").strip()
        if line:
            return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"
    return ""


def inputs_for(manifest, task) -> Dict[str, Any]:
    """The lead's hire inputs, filled from the goal. A required input that a
    goal can't answer (an account, a folder, a web address) is refused in a
    sentence, so the person can pick another lead or say what it should be."""
    out: Dict[str, Any] = {}
    # `B2429`: a hire's inputs are kept plain, so a labeled goal fills them
    # from its title alone; its brief reaches the lead inside its sealed run.
    goal = task.title if getattr(task, "label_set", None) else (task.brief or task.title)
    for spec in manifest.inputs:
        if spec.get("optional") or spec.get("default") is not None:
            continue
        kind = spec.get("kind")
        if kind not in FILLABLE:
            raise ApolloRefused(f"{manifest.name} needs “{spec['label']}” to run, which a goal "
                                f"doesn't say. Pick another lead, or hire it in Agents.", 409)
        if kind == "text":
            out[spec["key"]] = goal[:300]
        elif kind == "long_text":
            out[spec["key"]] = goal[:4000]
        elif kind == "list":
            out[spec["key"]] = [task.title[:200]]
        elif kind == "choice":
            out[spec["key"]] = (spec.get("choices") or [""])[0]
        elif kind == "boolean":
            out[spec["key"]] = False
        elif kind == "number":
            out[spec["key"]] = 0
        elif kind == "time":
            out[spec["key"]] = "09:00"
    return out


def apollos_model(db, owner: str, task) -> Tuple[Optional[str], Optional[str]]:
    """The endpoint and model Apollo talks on in the goal's chat (its space's,
    or Apollo's own), or `(None, None)`.

    The owner's test, 2026-11-25: a goal set up and started never reached the
    model ("pressing go doesn't start the LLM on the goal"). A lead's run named
    no model, so it took the scheduled-work chain (Settings → *Model for
    scheduled tasks*, then Utility, then the default chat model), and on an
    install where none of those is set the run stopped at "No model yet" while
    Apollo itself was talking on a local model the whole time. A goal now runs
    on the model Apollo is on.
    """
    try:
        from core.database import Session as DbSession
        from src.apollo import spaces as S
        sid = S.chat_for(db, owner, task.space_id or None)
        sess = db.query(DbSession).filter(DbSession.id == sid, _owned(DbSession, owner)).first()
    except Exception:
        return None, None
    url = (getattr(sess, "endpoint_url", "") or "").strip()
    model = (getattr(sess, "model", "") or "").strip()
    return (url, model) if url and model else (None, None)


PICK_ANOTHER = "Pick another model for this goal."


def swap_line(endpoint_url: Optional[str], model: Optional[str]) -> str:
    """`B2510`. Whether the goal's model has to unload another from the local
    model server first, in one sentence (`src/model_swap.say`), or "". The
    unload itself happens when the run's first call reaches the server
    (`llm_core._local_model_slot`); this is the goal saying so as it starts."""
    if not endpoint_url or not model:
        return ""
    try:
        from src import model_swap
        return model_swap.plan(endpoint_url, model)["say"]
    except Exception:
        logger.debug("Could not read the model server for %s", model, exc_info=True)
        return ""


def _on_it(manifest) -> str:
    return f"{manifest.name} is on it."


def say_what_unloads(scheduled_task_id: Any) -> Optional[str]:
    """The goal this run leads says what its model has to unload first
    (`swap_line`), just before the run starts (`TaskScheduler.start_apollo_run`).
    Here rather than in `prepare`: the server is asked with no transaction open,
    so no change of anyone's waits on it. Return the restart ID read before
    lookup so the scheduler can reject a superseded dispatch afterwards."""
    from core.database import ApolloTask, SessionLocal
    from src.agents import hires as H
    from src.agents.catalogue import get_agent
    restart_id = None
    db = SessionLocal()
    try:
        hire = H.hire_for_task(db, scheduled_task_id)
        task = apollo_task_for_hire(db, getattr(hire, "id", None))
        restart_id = getattr(task, "restart_id", None)
        manifest = get_agent(task.owner, task.lead_agent) if task is not None and task.lead_agent else None
        if manifest is None or task.state != "working" or task.next_step != _on_it(manifest):
            return restart_id
        goal_id, line = task.id, _on_it(manifest)
        url, model, _picked = goal_model(db, task.owner, task)
        db.rollback()
        swap = swap_line(url, model)
        if not swap or len(line) + 1 + len(swap) > T.LINE_MAX:
            return restart_id
        (db.query(ApolloTask).filter(ApolloTask.id == goal_id, ApolloTask.state == "working",
                                     ApolloTask.next_step == line, ApolloTask.restart_id == restart_id)
         .update({ApolloTask.next_step: f"{line} {swap}"}, synchronize_session=False))
        db.commit()
    except Exception:
        db.rollback()
        logger.debug("Could not say what %s's model unloads", scheduled_task_id, exc_info=True)
    finally:
        db.close()
    return restart_id


def pick_model(db, owner: str, task, endpoint_url: Any, model: Any) -> None:
    """Keep the model the person picked on the goal (its root), checked now:
    a model no endpoint lists is refused with the sentence that says so.

    The owner's test on Cybertooth (2026-12-04): he started a goal again with
    Gemma 4 E4B picked, and the goal kept running on what Apollo's chat was
    on, then on the Background Tasks model. The pick never reached the goal.
    """
    model = str(model or "").strip()
    url = str(endpoint_url or "").strip()
    if not model:
        return
    if not url:
        url = _listed_at(db, owner, model) or ""
        if not url:
            short = model.rstrip("/").split("/")[-1]
            raise ApolloRefused(f"{short} isn't listed by any endpoint now. {PICK_ANOTHER}", 409)
    from src.endpoint_resolver import usable_model_problem
    problem = usable_model_problem(url, model, owner=owner, then=PICK_ANOTHER, db=db)
    if problem:
        raise ApolloRefused(problem, 409)
    from src.apollo.fleet import root_of
    root = root_of(db, task)
    root.model, root.endpoint_url = model, url
    db.flush()


def _listed_at(db, owner: str, model: str) -> Optional[str]:
    """The chat URL of the first enabled endpoint the owner may use that lists
    `model`, or `None` (the scheduler's `_endpoint_listing`)."""
    from core.database import ModelEndpoint
    from src.auth_helpers import owner_filter
    from src.endpoint_resolver import build_chat_url, normalize_base
    from routes.model_routes import offered_models
    q = owner_filter(db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True),  # noqa: E712
                     ModelEndpoint, owner)
    for ep in q.all():
        if model in offered_models(ep):
            return build_chat_url(normalize_base(ep.base_url or ""))
    return None


def goal_model(db, owner: str, task) -> Tuple[Optional[str], Optional[str], bool]:
    """`(endpoint_url, model, picked)` every agent on `task`'s goal runs on:
    the model the person picked for the goal, else Apollo's (`apollos_model`)."""
    from src.apollo.fleet import root_of
    root = root_of(db, task)
    if getattr(root, "model", None):
        return getattr(root, "endpoint_url", None), root.model, True
    url, model = apollos_model(db, owner, task)
    return url, model, False


def _run_on(first, task, url: Optional[str], model: Optional[str], *, picked: bool = False) -> None:
    """Put the goal's model on an agent's run. A model the person picked for
    the goal is every agent's on it, a saved agent's too. With no pick, a lead
    Apollo wrote for the goal follows Apollo's model and a saved agent's run
    keeps a model it already names."""
    from src.apollo.goal_lead import is_goal_lead
    if first is None or not model:
        return
    if picked:
        first.endpoint_url = url or None     # none: the scheduler finds where it's listed
        first.model = model
        return
    if not url:
        return
    if is_goal_lead(task.lead_agent) or not (first.endpoint_url and first.model):
        first.endpoint_url = url
        first.model = model


def _hand_back_after(db, task, scheduled_task_id: Optional[str]) -> None:
    """Its team's reports were handed to the run that stopped; the next run of
    the lead gets them again."""
    try:
        from core.database import TaskRun
        from src.apollo import fleet as F
        last = (db.query(TaskRun.started_at).filter(TaskRun.task_id == scheduled_task_id)
                .order_by(TaskRun.started_at.desc()).first())
        F.hand_back(db, task.owner, task, last[0] if last else None)
    except Exception:
        logger.debug("Could not hand %s's reports back after its run stopped", task.id, exc_info=True)


#: A run that stopped at its own limit, not because anything went wrong: the
#: scheduler's words for a task's timeout (`TaskScheduler`, `P8-32`).
OUT_OF_TIME = re.compile(r"^\s*Timed out after\b")


def _person_stopped(task) -> bool:
    return task.state == "needs_you" and task.question == STOPPED


def report_failed(db, scheduled_task_id: Optional[str], why: str, *,
                  post: Optional[Callable[[str, str, Dict[str, Any]], None]] = None,
                  starts: Optional[List[str]] = None) -> Optional[str]:
    """A lead's run stopped before it reported. The goal says so and waits on
    the person, instead of reading Working with nothing happening (owner's test,
    2026-11-25). Returns the line said in Apollo's chat, or `None` for a run
    that is not an Apollo goal's.

    A run that only ran out of its own time, with its plan open, is sent back
    to it instead (`keep_going`, the owner's Keystone test, 2026-12-05: the
    prep-checks goal sat on Needs you after its 20 minutes). Its next run goes
    in `starts`, for the caller to start; without `starts` it asks as before."""
    from src.agents import hires as H
    hire = H.hire_for_task(db, scheduled_task_id)
    task = apollo_task_for_hire(db, getattr(hire, "id", None))
    if task is None or task.state == "done" or _person_stopped(task):
        return None
    reason = _first_line(why, 480) or "It stopped before it said why."
    if starts is not None and OUT_OF_TIME.match(str(why or "")):
        from src.apollo import progress as P
        open_steps, of = P.left(db, task)
        if open_steps and keep_going(db, task, open_steps, of):
            _hand_back_after(db, task, scheduled_task_id)
            db.flush()  # prepare_all commits the continuation with its reason
            starts.extend(prepare_all(db, task.owner, [task.id]))
            return None
    T.set_state(task, "needs_you", question=f"The lead's run stopped: {reason} Run it again?",
                next_step=None, ask="run_stopped")
    _hand_back_after(db, task, scheduled_task_id)
    db.commit()
    line = f"“{task.title}” needs you: the lead's run stopped. {reason}"
    if post is not None:
        try:
            post(task.owner, line, {"apollo_task": task.id, "kind": "run_failed"})
        except Exception:
            logger.warning("Could not say in Apollo's chat that %s's run stopped", task.id, exc_info=True)
    return line


# What stands where an answer would when the model gave none: the agent loop's
# own sentence for an empty reply (`agent_loop._empty_response_fallback`), the
# line it writes for an error from the endpoint, and the scheduler's
# placeholder. Each reached `report_landed` as the lead's report, so a goal on
# a model that was unloaded, or an endpoint that was down, read **Done** with
# that sentence as its outcome.
EMPTY_ANSWERS = (empty_replies.EMPTY, "(no output)",
                 "I gathered some search results but couldn't pull a clean answer together. Want me "
                 "to try a more specific question, or summarize what I did find?")
_STREAM_ERROR = re.compile(r"\*\[Stream error: (.*?)\]\*", re.S)
_CUT_OFF = re.compile(r"\*\[Stream error: (?:(?!\]\*).)*\]\*\s*$", re.S)


def model_gave_nothing(answer: Any, model: Any = None) -> Optional[str]:
    """Why, when a run's "answer" holds no word of the model's: only Pantheon's
    own notice that the model gave none, or only its reasoning. `None` for any
    real answer. With `model`, it is named and the likely cause follows
    (`stop_cause`): a goal never reads Done, or stops, on an empty run without
    saying why (the owner's test on Cybertooth, 2026-12-04)."""
    text = str(answer or "").strip()
    errors = _STREAM_ERROR.findall(text)
    rest = _STREAM_ERROR.sub("", text)
    for notice in EMPTY_ANSWERS:
        rest = rest.replace(notice, "")
    rest, why = empty_replies.without_notices(rest)
    who = model_words(model)
    # The cause follows only for a caller that knows the run (`model` given,
    # even empty); a bare check answers the plain sentence.
    cause = (lambda err: stop_cause(err, model)) if model is not None else (lambda err: "")
    if rest.strip():
        if _said_something(rest):
            return None
        return f"{who} only reasoned, with no answer or tool call. {cause('')}".strip()
    if errors:
        err = _first_line(errors[-1], 140).rstrip(".")
        return f"{who} stopped with an error: {err}. {cause(err)}".strip()
    return f"{who} {why or 'answered nothing'}. {cause('')}".strip()


def model_words(model: Any) -> str:
    """A model as the person picked it, short (`google/gemma-4-e4b` is
    `gemma-4-e4b`), or "Its model" when the run's model isn't known."""
    short = str(model or "").strip().rstrip("/").split("/")[-1]
    return short or "Its model"


def _said_something(text: str) -> bool:
    """Whether `text` holds an answer once the model's reasoning is taken out
    (`<think>` blocks): a reasoning model that stopped mid-thought said none."""
    try:
        from src.text_helpers import strip_think
        return bool(strip_think(text, prose=False).strip())
    except Exception:
        return True


#: What a model server's error usually means, and what to do about it. Read
#: off the error itself, so it needs no model to explain a model that failed.
_CAUSES = (
    (re.compile(r"fail\w* to load|could not load|not loaded|no models? (are )?loaded|unload|out of memory|"
                r"\boom\b|insufficient (vram|memory)", re.I),
     "The model server couldn't load it, often because other loaded models hold the memory it "
     "needs. Unload them in your model server, then run it again."),
    (re.compile(r"connect|refused|unreachable|timed? ?out|reset by peer|name resolution", re.I),
     "The model server didn't answer. Check that it is running and Pantheon can reach it."),
    (re.compile(r"context|too (long|many tokens)|maximum.*tokens|n_ctx", re.I),
     "The prompt is longer than the context the model is loaded with. Load it with a larger "
     "context, or pick a model with more."),
)
_SMALL = ("A small local model often stops like this when the prompt fills its context; a larger "
          "model, or a larger context, usually gets through.")


def stop_cause(error: Any, model: Any = None) -> str:
    """The likely cause of a run that stopped, and what to try, in a sentence
    or two (`failure_explain`'s way: no model needed). Empty when the error
    says nothing this knows; with no error and a known model, the cause a
    small model's empty answer usually has."""
    text = str(error or "")
    for pattern, words in _CAUSES:
        if text and pattern.search(text):
            return words
    return _SMALL if not text and model else ""


NOT_STARTED = "The lead's run couldn't start. Run it again?"


def did_not_start(db, owner: str, task_id: Any, *, scheduled=(), restart_id=None):
    """A refusal belongs only to the dispatch that requested the run.
    After slow model lookup, a replacement may already be running or parked."""
    from core.database import ApolloTask
    task = T.get(db, owner, task_id)
    # As in settle, claim the still-current goal and re-read under that lock.
    current = db.query(ApolloTask).filter(
        ApolloTask.id == task.id, ApolloTask.owner == task.owner,
        ApolloTask.state == "working", ApolloTask.restart_id == restart_id,
    ).update({ApolloTask.updated_at: ApolloTask.updated_at}, synchronize_session=False)
    db.expire_all()
    if current and (not scheduled or set(scheduled).intersection(run_task_ids(db, task))):
        if run_now(db, task)["status"] not in ("going", "queued", "asking", "deferred"):
            T.set_state(task, "needs_you", question=NOT_STARTED, next_step=None)
    db.commit()
    return task


def run_did_not_start(scheduled_task_id: Any) -> bool:
    """`did_not_start` for a caller that holds the scheduled run rather than
    the task: the `fleet` tool, whose teammate's run the scheduler didn't
    take. True when a task was told. Never raises into the lead's run."""
    from core.database import SessionLocal
    from src.agents import hires as H
    db = SessionLocal()
    try:
        hire = H.hire_for_task(db, scheduled_task_id)
        task = apollo_task_for_hire(db, getattr(hire, "id", None))
        if task is None:
            return False
        did_not_start(db, task.owner, task.id, scheduled=[scheduled_task_id])
        return True
    except Exception:
        logger.warning("Could not say that run %s didn't start", scheduled_task_id, exc_info=True)
        return False
    finally:
        db.close()


def apollo_task_for_hire(db, hire_id: Optional[str]):
    if not hire_id:
        return None
    from core.database import ApolloTask
    return db.query(ApolloTask).filter(ApolloTask.hire_id == hire_id).first()


class AlreadyStarted(ApolloRefused):
    """Another start of the goal went through while this one was on its way."""


def _give_lead(db, task, hire, had: Optional[str]) -> None:
    """Put this hire on the goal in place of `had`, the one it had when it was
    read. When another start has put one on it since, this start is one too
    many: its hire goes and nothing else is touched."""
    from sqlalchemy.orm.attributes import set_committed_value
    from core.database import ApolloTask
    from src.agents import hires as H
    db.flush()
    given = db.query(ApolloTask).filter(
        ApolloTask.id == task.id,
        ApolloTask.hire_id.is_(None) if had is None else ApolloTask.hire_id == had,
    ).update({ApolloTask.hire_id: hire.id}, synchronize_session=False)
    if not given:
        H.fire(db, hire)
        raise AlreadyStarted("Its lead has just been started.", 409)
    set_committed_value(task, "hire_id", hire.id)


def prepare(db, owner: str, task, *, endpoint_url: Optional[str] = None,
            auth_manager: Any = None, by_person: bool = False) -> Tuple[Optional[str], str]:
    """Make (or reuse) the lead's hire for `task` and say which scheduled task
    to run. `(task_id, "")` to start, or `(None, sentence)` when it can't —
    in which case the task already says why (Needs you, with its question)."""
    from src.agents import hires as H
    from src.agents.catalogue import get_agent
    from core.database import AgentHire, ScheduledTask

    if task.state == "done":
        raise ApolloRefused("That task is done. Start a new one to do more.", 409)
    if not task.lead_agent:
        raise ApolloRefused("No agent leads this yet. Pick a lead from your roster first.", 409)
    if task.state == "needs_you" and run_now(db, task)["status"] in ("going", "queued"):
        # The lead asked, and its run is still on its last words. One run of
        # a lead at a time (`TaskScheduler.start_apollo_run`), so a start
        # here starts nothing; it used to clear the question, read Working
        # and answer "started", and the asking run's last words were then
        # taken as the goal's report. Said instead, with the question kept.
        # An answer does not come this way: it sets the goal Working first
        # and reaches a run that reads it (`report_landed`).
        raise ApolloRefused("Its lead is still finishing its last run. Try again in a moment.", 409)
    chat_url, chat_model, picked = goal_model(db, owner, task)
    if endpoint_url is None or picked:
        endpoint_url = chat_url       # the model the run will be on (see `_run_on`)
    if endpoint_url is None:
        try:
            from src.task_endpoint import resolve_task_endpoint
            endpoint_url, _model, _h = resolve_task_endpoint(owner=owner)
        except Exception:
            endpoint_url = None
    if task.space_id:
        from src.apollo import spaces as S
        sc = S.scope(db, owner, task.space_id, "memory")
        if sc.local_only and B.billed(endpoint_url):
            sentence = S.LOCAL_ONLY.format(name=sc.names.get(sc.edge, "This space"))
            T.set_state(task, "needs_you", question=sentence)
            db.flush()
            return None, sentence
    ok, sentence = B.may_spend(task, endpoint_url)
    if ok:
        from src.apollo.fleet import root_of
        root = root_of(db, task)
        if root is not task:
            # A delegate spends the goal's budget too (`report_landed` charges
            # both), so the goal's cap holds across its whole team.
            ok, sentence = B.may_spend(root, endpoint_url)
        if ok:
            # `B2556`: a goal on a board that spends a group's budget stops
            # once the group's month is spent, as it does at its own cap.
            from src import group_budget
            ok, sentence = group_budget.may_spend(db, root, endpoint_url)
    if not ok:
        T.set_state(task, "needs_you", question=sentence)
        db.flush()
        return None, sentence
    manifest = get_agent(owner, task.lead_agent)
    if manifest is None:
        raise ApolloRefused("Its lead agent is gone from your roster. Pick another lead.", 409)
    hire = None
    if task.hire_id:
        hire = db.query(AgentHire).filter(AgentHire.id == task.hire_id,
                                          AgentHire.owner == owner).first()
        if hire is not None and hire.agent_id != manifest.id:
            H.fire(db, hire)       # the lead changed: the old hire goes
            hire = None
    if hire is None:
        had = task.hire_id
        try:
            hire = H.make_hire(db, owner=owner, manifest=manifest,
                               inputs=inputs_for(manifest, task),
                               name=task.title[:NAME_MAX], status="trial",
                               auth_manager=auth_manager)
        except H.HireRefused as refused:
            raise ApolloRefused(refused.sentence, refused.status)
        _give_lead(db, task, hire, had)
    elif hire.status == "attention":
        # Starting the goal again is this hire's switch back on. A hire that
        # was parked (its run came back empty twice, or it hit its runs for
        # the day) waits in Agents for that switch; a goal's lead is not
        # listed there, so every later start was skipped as "paused" and the
        # goal could never run again. A limit that still holds parks it again,
        # with its reason, when the run is planned (`runtime.plan_for_task`).
        hire.status, hire.attention = "trial", None
        H.compile_hire(db, hire, manifest)
    ids = H.task_ids_of(db, hire.id)
    if not ids:
        raise ApolloRefused(f"{manifest.name} has no way to start a run.", 409)
    first = db.query(ScheduledTask).filter(ScheduledTask.id == ids[0]).first()
    if first is not None:
        first.prompt = APOLLO_TASK_PROMPT
        _run_on(first, task, chat_url, chat_model, picked=picked)
        if task.label_set and task.session_id:
            # `B2429`: a labeled goal's lead writes into the goal's own
            # labeled chat, so its run is held to the goal's labels
            # (`TaskScheduler._execute_llm_task`) and its transcript is sealed.
            first.session_id = task.session_id
    carrying = task.state == "working" and str(task.next_step or "").startswith(CARRYING_ON)
    # A lead sent back to its own plan (`keep_going`) keeps the step it carries on from.
    T.set_state(task, "working", next_step=task.next_step if carrying else _on_it(manifest))
    from src.apollo import progress as P
    P.note(db, task, None)        # a run is being started: nothing is stalled
    if by_person:
        # Commit the person's restart with Working. During model lookup the
        # previous run is still the newest row. It never supplied a report.
        last = run_now(db, task)
        if last.get("ended") == "aborted" and last["run_task_id"] == ids[0]:
            task.restart_after_run = last["run_id"]
            task.restart_id = str(uuid.uuid4())
    db.flush()
    return ids[0], ""


PLAN_LINES = (
    "Before anything else, call `update_plan` with your plan for this goal: a short checklist, one "
    "`- [ ] step` a line, in the order you will do them. Call it again with the whole checklist "
    "each time a step is finished (`- [x] step`). {who} watches that plan on the goal, so it is "
    "how they see where you are. Writing the plan is not doing the work: go straight on to the "
    "first step. Tick every step you finished before you report: a step left open tells {who} "
    "it was not done, and the goal goes back to them.")
PLAN_AGAIN_LINES = (
    "The plan your earlier run on this left is in your context, with what it ticked. Carry on "
    "from its first open step. Don't redo a ticked step unless it has to be done again, and "
    "keep that plan up to date rather than starting a new one.")
RULES_MAX = 12
RULE_MAX = 240
HANDS_LINES = (
    "Your shell, files and screen are {who}'s own workstation, a real Linux computer kept for this "
    "work, not Pantheon's server. Run commands there with `bash` (sudo works, and nothing asks "
    "for a password), and say in your report what each one left behind.")
HANDS_DOWN_LINES = (
    "{who}'s workstation is off right now, so a command or a file write has nowhere to run. If "
    "the goal needs it, say so in your report rather than trying another way.")
#: `B2761`. In place of `HANDS_LINES` on a goal asked for in the VM.
HANDS_VM_LINES = (
    "{who} asked for this goal to be done in the VM, their own workstation, on its screen, where they "
    "can watch. Work it with `computer`: look, do one thing, look again. If the VM is off, turn it on "
    "with `computer` power_on. Hand a part on only when it needs no hands, and say in your report what "
    "the last screenshot showed.")
HAND_TOOLS = frozenset({"bash", "python", "write_file", "edit_file", "apply_patch", "computer"})


def apollo_brief(task, manifest, *, owner: Optional[str], plans: bool = False,
                 hands: Optional[bool] = None, again: bool = False, vm: bool = False) -> str:
    """The lead's system prompt for an Apollo goal: Apollo's brief over the
    agent's runbook, which says how it works rather than what to do.

    `plans`: the run holds `update_plan`, and is told to write its plan first
    (the board draws it, `progress.set_plan`). `hands`: True when the run holds
    a tool that works in the person's workstation and that workstation is up,
    False when it holds one and it is down, None when it holds none. `again`:
    an earlier run of this lead left a plan, which rides in its context. `vm`:
    the person asked for this goal in the VM (`vm_request.brief_asks`)."""
    from src.agents.runtime import CARRY_HEADING, REPORT_HEADING
    who = owner or "the person"
    lines = [
        f"You are {manifest.name}, leading a goal that Apollo, {who}'s partner in Pantheon, "
        f"handed you: {task.title}",
        "",
        "Do that goal. Work the way your runbook below works — its steps, its care, its "
        "limits — on the goal rather than on the runbook's usual job. Use only the tools you "
        "are given. If the goal needs something you can't do or don't have, say so plainly in "
        "your report rather than trying another way. Where an action needs the person's yes, "
        "Pantheon's own approval card does the asking: make the call, never ask in words.",
        "",
    ]
    if plans:
        lines += [PLAN_LINES.format(who=who), ""]
        if again:
            lines += [PLAN_AGAIN_LINES, ""]
    if vm:
        lines += [HANDS_VM_LINES.format(who=who), ""]
    elif hands is not None:
        lines += [(HANDS_LINES if hands else HANDS_DOWN_LINES).format(who=who), ""]
    lines += [
        "When you are done, your last message is your answer, and it ends with these sections:",
        "",
        REPORT_HEADING,
        f"- the outcome first, in one line (`{V.NOT_DONE_MARK}` first when any part isn't "
        "met), then what you did and left behind, a line each",
    ]
    if manifest.memory != "none":
        lines += ["", CARRY_HEADING,
                  "- only what your next run needs to remember (or the single word: nothing)"]
    lines += ["", "# Runbook", "", manifest.runbook.strip()]
    return "\n".join(lines)


def _hands(db, owner: Optional[str], task) -> Optional[bool]:
    """Whether this task's lead holds a tool that works in the person's
    workstation, and whether that workstation is up (`apollo_brief`)."""
    from src.apollo import fleet as F
    try:
        held = set(F._held(db, owner, task)["tools"])
    except Exception:
        return None
    if not (held & HAND_TOOLS):
        return None
    try:
        from src.workstation_access import routes_tools
        return bool(routes_tools(owner))
    except Exception:
        return False


def _stated_rules(db, owner: Optional[str], task) -> List[str]:
    """The person's stated rules and preferences that reach this task's space,
    newest first, a line each. Empty when there are none or they can't be read:
    rules are help for the lead, never a gate on its run."""
    if not owner:
        return []
    try:
        from src.apollo import knows as K
        from src.apollo import spaces as S
        found = K.stated_rules(owner, limit=RULES_MAX,
                               where=S.scope(db, owner, task.space_id or None, "memory"))
    except Exception:
        logger.debug("Could not read %s's stated rules for a lead", owner, exc_info=True)
        return []
    out = []
    for r in found:
        line = " ".join(str(r or "").split())
        if line:
            out.append(line if len(line) <= RULE_MAX else line[: RULE_MAX - 1].rstrip() + "…")
    return out


def goal_is_from_outside(db, task) -> bool:
    """Whether this goal's own words came from outside Pantheon: an alert as its
    source sent it, or a card made from a repository's issue (or a story under
    one). Read off the goal, so one made before this was asked is answered too."""
    from core.database import Card
    from src.telemetry_alerts import GOAL_KIND
    if task.kind == GOAL_KIND and task.started_by == "apollo":
        return True
    card = db.query(Card).filter(Card.goal_id == task.id).first()
    if card is None:
        return False
    above = db.get(Card, card.parent_id) if card.parent_id else None
    return any(c is not None and c.source == "issue" for c in (card, above))


def apollo_plan_parts(db, hire, manifest, run_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """For a hire that belongs to an Apollo task: its system prompt and the
    brief as context. `None` for every other hire, which runs as before.

    A goal's own brief is the person's (or Apollo's, from their words) and
    reaches its lead as their own material. **A delegate's brief is another
    agent's words** — the lead above it wrote them, perhaps after reading a
    page — so it reaches the delegate as outside content and arms its approval
    gate from the first step (the owner's brief: "another agent's message is
    data, not an order"). That is what lets a hand-off itself run without a
    card (`tool_capabilities._ACTION_CAPABILITIES["fleet"]`): what a hand-off
    could launder, the delegate's own gate still asks about.

    What the person answered (`progress.said`) is theirs, and rides beside the
    brief until a run of this lead reports (`report_landed`). The question it
    answers (`progress.asked`) is the lead's own earlier writing, so it rides
    along as outside content. So do the rules
    and preferences they stated (`knows.stated_rules`, in the task's space):
    they reached Apollo's own chat and never the agent doing the work.

    The plan an earlier run of this lead left (`progress.checklist`) rides
    along too, so a second run carries on instead of starting over. It is a
    model's own writing, perhaps after reading a page, so it goes in as outside
    content like a teammate's report does. One this same run wrote before it
    stopped for a yes says so (`written_in_run`): handed back when the run goes
    on, it brings in nothing the yes was not given over
    (`TaskScheduler._run_agent_loop`)."""
    task = apollo_task_for_hire(db, getattr(hire, "id", None))
    if task is None:
        return None
    from src.prompt_security import own_context_message, untrusted_context_message
    from src.apollo import fleet as F
    from src.apollo import progress as P
    body = task.brief or task.title
    link = F.link_of(db, task.id)
    said = P.said(db, task)
    if said:
        P.heard(db, task)        # this run reads it; one that was already going did not
    if link is None:
        # The goal and the person's answer are both theirs: one block, as
        # before. A goal made of what someone outside wrote says which part is
        # theirs inside, and starts with its approval gate armed.
        context = [own_context_message("the goal Apollo handed you",
                                       f"{body}\n\n{said}" if said else body,
                                       arm_tool_gate=goal_is_from_outside(db, task))]
    else:
        by = F._agent_name(hire.owner, link.from_agent)
        context = [untrusted_context_message(f"the brief {by} handed you", body)]
        if said:
            context.append(own_context_message(
                f"what {hire.owner or 'the person'} said about this since", said))
    asked = P.asked(db, task)
    if asked:
        # What the lead itself asked, which the answer above is to. A model
        # wrote it, so it is data here and never the person's instruction.
        context.append(untrusted_context_message(
            "the question your earlier run asked, which “I answered” above replies to", asked))
    rules = _stated_rules(db, hire.owner, task)
    if rules:
        context.append(own_context_message(
            f"how {hire.owner or 'the person'} wants work done (rules and preferences they stated)",
            "\n".join(f"- {r}" for r in rules)))
    earlier = P.checklist(db, task)
    if earlier:
        left = untrusted_context_message("the plan your earlier run on this left", earlier)
        if P.written_since(db, task, _started_at(db, run_id)):
            left["metadata"]["written_in_run"] = run_id
        context.append(left)
    nudge = keep_going_note(db, task, hire.owner or "the person")
    if nudge:
        # Pantheon's own words: its run ended before the goal was done, and it
        # was sent back to it rather than to the person (`keep_going`).
        context.append(own_context_message("Pantheon's note on why this run started", nudge))
        failed_call = _failed_call(db, task) if _sent_back(task) == V.FAILED else ""
        if failed_call:
            context.append(untrusted_context_message("the call that failed last in your earlier run", failed_call))
    team = F.plan_parts(db, task)
    from src import vm_request
    vm = vm_request.brief_asks(task.title, body, *str(said or "").splitlines())
    prompt = apollo_brief(task, manifest, owner=hire.owner, plans=True,
                          hands=_hands(db, hire.owner, task), again=bool(earlier), vm=vm)
    if team["lines"]:
        prompt = prompt.replace("\n# Runbook", "\n" + "\n\n".join(team["lines"]) + "\n\n# Runbook", 1)
    return {"system_prompt": prompt,
            "context_messages": context + team["context_messages"],
            "ceiling": team["ceiling"], "fleet": team["fleet"], "plans": True,
            "goal": task.title if link is None else None,
            "handed": team["handed"], "vm_asked": vm, "card": _works_a_card(db, task.id)}


def _started_at(db, run_id: Optional[str]):
    from src.agents.runtime import run_started_at
    return run_started_at(db, run_id)


def _works_a_card(db, task_id: Any) -> bool:
    try:
        from src.boards.goals import works_a_card
        return works_a_card(db, task_id)
    except Exception:       # boards are help to a run, never a gate
        logger.debug("could not tell whether goal %s works a card", task_id, exc_info=True)
        return False


def run_tokens(db, run_id: Optional[str]) -> int:
    if not run_id:
        return 0
    from sqlalchemy import func
    from core.database import Event
    total = db.query(func.coalesce(func.sum(Event.input_tokens), 0)
                     + func.coalesce(func.sum(Event.output_tokens), 0)).filter(
        Event.run_id == run_id).scalar()
    return int(total or 0)


def prepare_all(db, owner: str, task_ids: List[str], endpoint_url: Optional[str] = None) -> List[str]:
    """The scheduled runs to start for the fleet's next tasks. A task that
    can't start (its budget, a local-only space) already says why."""
    out: List[str] = []
    for tid in dict.fromkeys(task_ids or ()):
        try:
            t = T.get(db, owner, tid)
        except ApolloRefused:
            continue
        if t.state == "done" or _person_stopped(t):
            continue
        try:
            run, _why = prepare(db, owner, t, endpoint_url=endpoint_url)
        except AlreadyStarted:
            continue
        except ApolloRefused as refused:
            T.set_state(t, "needs_you", question=refused.sentence)
            run = None
        if run:
            out.append(run)
    db.commit()
    return out


def report_landed(db, scheduled_task, run_id: Optional[str], answer: str,
                  checks: Optional[List[Dict[str, Any]]] = None, *,
                  endpoint_url: Optional[str] = None,
                  post: Optional[Callable[[str, str, Dict[str, Any]], None]] = None,
                  start: Optional[Callable[[str], None]] = None,
                  steps: Optional[List[Dict[str, Any]]] = None,
                  last: Optional[str] = None) -> Optional[str]:
    """A lead's run finished. Charge its tokens, move the task on, and say one
    line in Apollo's chat. Returns that line, or `None` when the run has
    nothing to announce.

    `steps`: the scheduler's record of what this run did, when the caller has
    it. With it, a lead that only talked is told from one that worked
    (`goal_steps`); without it, nothing that ran is judged. `last`: what the run said
    after its last call on the goal, when the caller kept it. `answer` is all
    it said, from its first word, so a lead that announced a step and then
    fell silent read as one that had reported (`apollo.verdict`)."""
    from src.agents import hires as H
    from src.agents.runtime import failed
    hire = H.hire_for_task(db, getattr(scheduled_task, "id", None))
    task = apollo_task_for_hire(db, getattr(hire, "id", None))
    if task is None:
        return None
    if endpoint_url is None:
        endpoint_url = getattr(scheduled_task, "endpoint_url", None)
        if not endpoint_url:
            try:
                from src.task_endpoint import resolve_task_endpoint
                endpoint_url, _m, _h = resolve_task_endpoint(owner=task.owner)
            except Exception:
                endpoint_url = None
    from core.database import ApolloTask
    from src.apollo import fleet as F
    from src.apollo import progress as P
    # Stop (including Take it back) can commit while the lead is finishing.
    # As in settle, lock only this hire's goal and re-read it under the lock,
    # including on SQLite. A cached Working row must not undo the person's choice.
    db.flush()
    current = db.query(ApolloTask).filter(
        ApolloTask.id == task.id, ApolloTask.owner == task.owner, ApolloTask.hire_id == hire.id,
    ).update({ApolloTask.updated_at: ApolloTask.updated_at}, synchronize_session=False)
    if not current:
        db.commit()
        return None
    db.refresh(task)
    if task.state == "done" or _person_stopped(task) or (run_id and run_id == task.restart_after_run):
        # The person's Stop, restart or Mark done already settled this attempt.
        # Keep its accounting once. Its words cannot answer for a new attempt,
        # replace the acknowledgement, or start work.
        if not run_id or P.landed_run(db, task) != run_id:
            _charge(db, task, run_tokens(db, run_id), endpoint_url)
            P.took(db, task, run_id)
        db.commit()
        return None
    if task.state == "working" and P.unheard(db, task):
        # The person answered while this run was still going: it had asked and
        # was saying its last words. Those are not the goal's report, and it
        # never read the answer. Its tokens are counted, and the lead runs
        # again with what they said, once this run has let go.
        spent = run_tokens(db, run_id)
        _charge(db, task, spent, endpoint_url)
        P.took(db, task, run_id)
        db.commit()
        for run in prepare_all(db, task.owner, [task.id], endpoint_url):
            if start is None:
                break
            try:
                start(run)
            except Exception:
                logger.warning("Could not run %s's lead again with the answer", task.id, exc_info=True)
        return None
    ran_on = getattr(scheduled_task, "model", None)
    nothing = model_gave_nothing(answer, ran_on)
    if not nothing and last is not None:
        # The endpoint failed in the middle of its last words: what stands
        # before the error is half a sentence, not a report.
        cut = _CUT_OFF.search(last)
        nothing = model_gave_nothing(cut.group(0), ran_on) if cut else None
    if nothing and task.state == "working":
        # No report landed: the model gave none. The goal asks, as it does
        # for any run that stopped, and what the person last said stays kept
        # for the run that does read it.
        return report_failed(db, getattr(scheduled_task, "id", None), nothing, post=post)
    spent = run_tokens(db, run_id)
    _charge(db, task, spent, endpoint_url)      # a fleet spends the goal's budget
    P.ran(db, task)          # a run reported: it read what the person said, and nothing is stalled
    if getattr(scheduled_task, "session_id", None):
        task.session_id = scheduled_task.session_id
    misses = failed(checks or [])
    starts: List[str] = []
    report, words = V.last_words(answer, last)
    outcome = _first_line(V.answer_in(report or words, task.title)) or _first_line(words)
    if misses:
        why = _first_line(misses[0].get("detail"), 480)
        T.set_state(task, "needs_you",
                    question=f"{why or 'The run did not deliver everything it should have.'} Run it again?",
                    next_step=outcome or None)
        line = f"“{task.title}” needs you: the run came back short. It's in the task."
    else:
        if task.state == "needs_you":
            # The lead asked its one question (or escalated) during the run:
            # the task waits on the person, whatever the run's last words were.
            moved = {"state": "needs_you", "start": [],
                     "line": f"“{task.title}” needs you: {task.question}" if task.question
                     else f"“{task.title}” needs you."}
        else:
            # A lead that reports with steps of its own plan still open has
            # not finished, whatever its last words say. Nor has one whose own
            # record doesn't bear out its word that it is done: nothing ran,
            # the last thing it tried failed, it ended on a question or without
            # a word, or it says itself that it isn't done (`apollo.verdict`).
            # A goal's lead is sent back to it, and then the person is asked; a
            # teammate's report says so to the lead above it, whose call it
            # then is. A run that leaves its team at work is not judged yet.
            open_steps, of = P.left(db, task)
            link = F.link_of(db, task.id)
            finishing = F.finishing(db, task)
            doubt = V.read(report=report, words=words, outcome=outcome, heard=last is not None,
                           steps=steps, everyones=goal_steps(db, task),
                           vouched=steps is not None and _vouched_for(db, task)) if finishing else None
            asked = V.question_in(report, words, outcome)
            report, outcome = report or words, outcome or "Finished."
            gone = [] if doubt or open_steps else P.left_out(db, task)
            if gone:
                # Its own call, made in its plan, and the person's to know of.
                outcome = _short(f"{outcome.rstrip('.')}. It left out of its plan: "
                                 f"{'; '.join(_short(g, 80) for g in gone)}.", T.LINE_MAX)
            if link is not None:
                if link.via == "delegate" and doubt == V.TALKED and not of:
                    report = f"(Reported without writing a plan or using a tool.)\n\n{report}"
                elif link.via == "delegate" and doubt in V.HEADED:
                    report = f"{V.HEADED[doubt]}\n\n{report}".strip()
                if open_steps and finishing:
                    report = (f"(Reported with {len(open_steps)} of {of} steps of its plan still "
                              f"open: {'; '.join(open_steps[:6])}.)\n\n{report}")
                moved = F.landed(db, task, report, outcome)
            elif open_steps and finishing:
                moved = (keep_going(db, task, open_steps, of)
                         or _unfinished(db, task, open_steps, of, outcome,
                                        asked=asked))
            elif doubt:
                moved = (keep_going(db, task, [], 0, why=doubt if of or doubt != V.TALKED else None)
                         or _doubted(db, task, doubt, outcome, planned=bool(of), steps=steps,
                                     asked=asked))
            else:
                moved = F.landed(db, task, report, outcome)
        starts = list(moved["start"])
        if moved["state"] is None:
            T.set_state(task, "done", outcome=outcome, next_step=None)
            line = f"Done: {task.title}. {outcome}"
        elif task.parent_id:
            # A child's progress is the goal's log; the person hears about the
            # goal, unless the fleet says something needs them.
            line = moved["line"]
        elif moved["state"] == "done":
            line = f"Done: {task.title}. {task.outcome or outcome}"
        else:
            line = moved["line"]
    P.took(db, task, run_id)
    db.commit()
    for run in prepare_all(db, task.owner, starts, endpoint_url):
        if start is None:
            break
        try:
            start(run)
        except Exception:
            logger.warning("Could not start the fleet's next run %s", run, exc_info=True)
    if post is not None and line:
        try:
            post(task.owner, line, {"source": "apollo", "apollo_task_id": task.id,
                                    "state": task.state})
        except Exception:
            logger.warning("Could not post Apollo's line for task %s", task.id, exc_info=True)
    return line


# ── a goal's lead keeps going on its own plan ─────────────────────────────
#
# The owner's Keystone test (2026-12-05): a goal on gemma-4-e4b stopped at 2 of
# 6 steps and read Needs you with "Ops lead reported with 4 of 6 steps of its
# plan still open ... Run it again, or mark it done?", a statement put as a
# chore. Its lead had written "I have updated the plan and am proceeding with
# setting up the initial build configuration" and ended its turn: a light model
# often ends a turn on what it is about to do. His ask: "Waiting on you" only
# when an agent needs more information or his authority over a decision
# flagged potentially destructive or design-shifting; otherwise Apollo checks
# its own process and decides the next step itself.
#
# So a goal's lead that reports with its plan open is sent straight back to it
# (`keep_going`), told so in its context (`KEEP_GOING_NOTE`), as is one that
# only talked and one whose run hit its own time limit. It goes back to the
# person only when its tries run out: `KEEP_GOING_MAX` in all since the person
# last spoke or started it, or `KEEP_GOING_IDLE` in a row that ticked no step.
# Then it asks what it needs to know, as a question (`needs_info`).

KEEP_GOING_MAX = 12
CARRYING_ON = "Carrying on:"
KEEP_GOING_IDLE = 2
KEEP_GOING_NOTE = (
    "Your last run on this ended before the goal was done{where}. Nobody was asked anything, and "
    "nobody is waiting on you: carry on now{step}, with your tools, and keep going step by step. "
    "Check your own work as you go and decide what's yours to decide. Escalate with the fleet tool "
    "only when you can't go on without {who}: needs_info, destructive or design_shift. Report only "
    "when every step of your plan is ticked.")
KEEP_GOING_NO_PLAN = (
    "Your last run on this answered without writing a plan or using a tool. Write your plan with "
    "`update_plan` now, then do its first step with your tools. Escalate with the fleet tool only "
    "when you can't go on without {who}.")


def keep_going(db, task, open_steps: List[str], of: int, *,
               why: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """Send `task`'s lead back to its own plan, or `None` when its tries have
    run out and the person is asked. `open_steps` and `of` are its plan
    (`progress.left`); none at all for a lead that wrote no plan. `why`: what
    its run doesn't bear out (`verdict.SENT_BACK`), where that is the reason."""
    from src.apollo import progress as P
    got = P.ensure(db, task)
    done = of - len(open_steps)
    tries = int(got.kept_going or 0)
    idle = 0 if (done > int(got.kept_going_done or 0)) else int(got.kept_going_idle or 0) + 1
    if tries >= KEEP_GOING_MAX or idle >= KEEP_GOING_IDLE:
        return None
    got.kept_going = tries + 1
    got.kept_going_idle = idle
    # Sent back over its report, it ticked nothing: that is no plan to begin counting from again.
    got.kept_going_done = max(done, int(got.kept_going_done or 0)) if why else done
    step = (V.SENT_BACK[why][0] if why
            else _short(open_steps[0]) if open_steps else "Write a plan and start on it")
    T.set_state(task, "working", next_step=f"{CARRYING_ON} {step}")
    db.flush()
    return {"state": "working", "start": [task.id], "line": None}


def keep_going_note(db, task, who: str) -> Optional[str]:
    """What the lead's next run is told when Pantheon sent it back to its plan
    (`keep_going`): `None` for a run the person started."""
    from src.apollo import progress as P
    if not P.kept_going(db, task):
        return None
    why = _sent_back(task)
    if why:
        return V.SENT_BACK[why][1].format(who=who)
    open_steps, of = P.left(db, task)
    if not of:
        return KEEP_GOING_NO_PLAN.format(who=who)
    where = f", with {of - len(open_steps)} of {of} steps of your plan ticked"
    step = f" from your first open step, “{_short(open_steps[0])}”" if open_steps else ""
    return KEEP_GOING_NOTE.format(where=where, step=step, who=who)


def _sent_back(task) -> Optional[str]:
    """What the lead's last run didn't bear out, when that is why it was sent
    back (`keep_going`), read from the goal's own next step."""
    step = str(getattr(task, "next_step", None) or "")
    return next((why for why, (said, _note) in V.SENT_BACK.items() if step == f"{CARRYING_ON} {said}"), None)


def _call_words(step: Dict[str, Any], limit: int = 160) -> str:
    """A recorded call and what it answered, in a line."""
    call = f"{step.get('tool')}: {_first_line(step.get('detail'), limit)}".rstrip(": ")
    said = _first_line(step.get("output"), limit)
    return f"{call} ({said})" if said else call


def _failed_call(db, task) -> str:
    """The call the lead's last run ended on, when it failed."""
    from core.database import TaskRun
    ids = run_task_ids(db, task)
    row = (db.query(TaskRun.steps).filter(TaskRun.task_id.in_(ids), TaskRun.steps.isnot(None),
                                          TaskRun.finished_at.isnot(None))
           .order_by(TaskRun.finished_at.desc()).first()) if ids else None
    step = V.last_failure(V.kept_steps(row[0])) if row else None
    return f"{step.get('tool')}: {step.get('detail') or ''}\n{step.get('output') or ''}".strip() if step else ""


def _short(text: Any, limit: int = 120) -> str:
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


UNFINISHED = ("{lead} stopped at “{step}” with {done} of {of} steps done, and made no headway on "
              "its own after {tries}. What does it need to know to get past it?")


def _unfinished(db, task, open_steps: List[str], of: int, outcome: str,
                asked: Optional[str] = None) -> Dict[str, Any]:
    """A goal whose lead ran out of tries with its plan part done: Needs you,
    asking what it needs to know, with what it reported kept as the next step.
    A lead that ended on a question of its own (`asked`) is asking just that."""
    from src.apollo import progress as P
    from src.apollo.chat import lead_name
    lead = lead_name(task.owner, task.lead_agent)
    tries = P.kept_going(db, task)
    question = UNFINISHED.format(lead=lead, step=_short(open_steps[0]), done=of - len(open_steps),
                                 of=of, tries="another try" if tries <= 1 else f"{tries} more tries")
    T.set_state(task, "needs_you", question=(asked or question)[:T.LINE_MAX], next_step=outcome or None,
                ask="needs_info")
    return {"state": "needs_you", "start": [],
            "line": f"“{task.title}” needs you: {lead} is stuck at “{_short(open_steps[0], 80)}”."}


ONLY_TALKED = ("{lead} only answered, with no plan and no tool, even when sent back to it: “{said}” "
               "Is that answer enough, or what should it do instead?")
ONLY_TICKED = ("{lead} ticked its plan, but no tool did anything, even when sent back to it: “{said}” "
               "Is that answer enough, or what should it do instead?")
SAYS_NOT_DONE = "{lead} says this isn't done: “{said}” What should it do about that?"
LAST_FAILED = ("{lead} says this is done: “{said}” But the last thing it ran failed: {call}. Is it done, "
               "or what should it do instead?")
ONLY_LOOKED = ("{lead} says: “{said}” But everything it ran only looked, so nothing was changed. Is it done, "
               "or what should it do instead?")
STAYED_SILENT = ("The lead's run stopped: {lead} ended without saying what came of it, even when sent "
                 "back to it. Run it again?")


def _doubted(db, task, why: str, outcome: str, *, planned: bool, steps=None,
             asked: Optional[str] = None) -> Dict[str, Any]:
    """A goal whose lead's word doesn't stand against its own run, twice
    (`apollo.verdict`): Needs you, with what it said and what its run shows,
    so taking its answer is one press (the board's Mark done) and it never
    reads Done on the lead's word alone."""
    from src.apollo.chat import lead_name
    lead = lead_name(task.owner, task.lead_agent)
    said = _short(outcome, 240)
    ask, kept = "needs_info", outcome or None
    if why == V.SILENT:
        question, line, ask, kept = (STAYED_SILENT.format(lead=lead), f"{lead} ended without saying what "
                                     "came of it.", "run_stopped", None)
    elif why == V.ASKED:
        question, line = asked or outcome, _short(asked or outcome, 240)
    elif why == V.NOT_DONE:
        question, line = SAYS_NOT_DONE.format(lead=lead, said=said), f"{lead} says it isn't done."
    elif why == V.FAILED:
        call = _call_words(V.last_failure(steps) or {}, 80)
        question = LAST_FAILED.format(lead=lead, said=_short(outcome, 160), call=call)
        line = f"the last thing {lead} ran failed."
    elif why == V.LOOKED:
        question = ONLY_LOOKED.format(lead=lead, said=said)
        line = f"{lead} says it changed something, but it only looked."
    else:
        question = (ONLY_TICKED if planned else ONLY_TALKED).format(lead=lead, said=said)
        line = f"{lead} answered without doing anything on it."
    T.set_state(task, "needs_you", question=_short(question, T.LINE_MAX), next_step=kept, ask=ask)
    return {"state": "needs_you", "start": [], "line": f"“{task.title}” needs you: {line}"}


def _revision_at(db, task):
    """Keep the latest revision boundary even if the person marked it
    done without ever starting a new run."""
    from core.database import ApolloMessage
    if not getattr(task, "done_at", None):
        return None
    revision = db.query(ApolloMessage.created_at).filter(
        ApolloMessage.owner == task.owner, ApolloMessage.goal_id == task.id,
        ApolloMessage.task_id == task.id, ApolloMessage.kind == "revision",
    ).order_by(ApolloMessage.created_at.desc()).first()
    return revision[0] if revision else None


def _evidence_since(db, task):
    """A child can be closed after the root. Its old work cannot vouch
    for a later revision. Keep the original completion time intact."""
    done = getattr(task, "done_at", None)
    revision = _revision_at(db, task)
    return max(done, revision) if revision else done


def goal_steps(db, task) -> List[Dict[str, Any]]:
    """The kept record of every run on `task`: its lead's, and those of anyone
    it handed work to. A goal opened again counts from when it was last done."""
    from core.database import TaskRun
    from src.apollo import fleet as F
    since, queue, out = _evidence_since(db, task), [task], []
    while queue:
        t = queue.pop(0)
        ids = run_task_ids(db, t)
        if ids:
            q = db.query(TaskRun.steps).filter(TaskRun.task_id.in_(ids), TaskRun.steps.isnot(None))
            if since is not None:
                q = q.filter(TaskRun.started_at >= since)
            for (text,) in q.order_by(TaskRun.started_at.desc()).limit(24).all():
                out += V.kept_steps(text)
        queue.extend(F.children(db, task.owner, t))
    return out


def _vouched_for(db, task) -> bool:
    """Whether work handed on under `task` counts by somebody's say rather
    than by a tool: a reviewer or the person passed it, or the person marked
    it done. A draft is words, and passed words are the work."""
    from core.database import ApolloFleetLink, ApolloMessage
    from src.apollo import fleet as F
    since, queue = _evidence_since(db, task), list(F.children(db, task.owner, task))
    while queue:
        t = queue.pop(0)
        queue.extend(F.children(db, task.owner, t))
        if t.state != "done" or (since is not None and (t.done_at is None or t.done_at < since)):
            continue
        link = db.query(ApolloFleetLink).filter(ApolloFleetLink.task_id == t.id).first()
        if link is not None and link.review_by:
            return True
        marks = db.query(ApolloMessage.id).filter(
            ApolloMessage.owner == task.owner, ApolloMessage.child_id == t.id,
            ApolloMessage.kind == "report", ApolloMessage.body.startswith(MARKED_BY))
        if since is not None:
            marks = marks.filter(ApolloMessage.created_at >= since)
        if marks.first():
            return True
    return False


# ── what the board is told while a run goes, and when one stops ────────────
#
# The owner's test (2026-11-25): a goal "shows Working with 0 tokens, the plan
# is just the goal". The scheduler now hands a lead's plan and tokens here as
# the run goes (`TaskScheduler._note_apollo_run`), and asks `settle` a moment
# after any run of a lead lets go, so a goal whose run stopped says so instead
# of reading Working for ever.

GOING = ("queued", "running")
SETTLE_AGAIN_SECONDS = 20
#: How soon a goal whose next run is on its way is asked again (`settle`).
START_OWED_AGAIN = 2.0


def note_plan(hire_id: Optional[str], plan: Any) -> bool:
    """A lead wrote (or ticked) its plan with `update_plan`. Kept on the task
    it leads, for the board. False for a run that leads no Apollo task, and
    for a "plan" with no step in it."""
    from core.database import SessionLocal
    from src.apollo import progress as P
    db = SessionLocal()
    try:
        task = apollo_task_for_hire(db, hire_id)
        if task is None:
            return False
        kept = P.set_plan(db, task, plan)
        db.commit()
        return kept
    finally:
        db.close()


def _charge(db, task, tokens: Any, endpoint_url: Optional[str]) -> None:
    """Charge a run's paid tokens to the task and to the goal above it (a
    fleet spends the goal's budget), and log what the goal was charged
    against its board's group (`B2556`, `src.group_budget`)."""
    from src import group_budget
    from src.apollo import fleet as F
    n = B.charge(task, tokens, endpoint_url)
    root = F.root_of(db, task)
    if root is not task:
        n = B.charge(root, tokens, endpoint_url)
    group_budget.charge(db, root, n)


def note_tokens(hire_id: Optional[str], tokens_in: Any, tokens_out: Any,
                endpoint_url: Optional[str] = None) -> int:
    """A stretch of a lead's run spent these tokens. Counted on the task
    whatever the model costs, so a goal on a local model no longer reads 0;
    charged to the goal's budget only when the model is API-billed
    (`budget.charge`), on the task and on the goal above it."""
    from core.database import SessionLocal
    from src.apollo import fleet as F
    from src.apollo import progress as P
    db = SessionLocal()
    try:
        task = apollo_task_for_hire(db, hire_id)
        if task is None:
            return 0
        total = P.add_tokens(db, task, tokens_in, tokens_out)
        _charge(db, task, total, endpoint_url)
        db.commit()
        return total
    finally:
        db.close()


def run_task_ids(db, task) -> List[str]:
    from src.agents import hires as H
    return list(H.task_ids_of(db, task.hire_id) or []) if getattr(task, "hire_id", None) else []


def disarm(db, scheduled_task_ids) -> int:
    """Take back the scheduler's own retry of runs that were put off for room.

    A run put off (`TaskDeferred`) leaves its scheduled task due again in two
    minutes (`next_run`), saying why (`deferred_until`, `defer_reason`). A
    goal's run is a trial hire's, which has no other use for `next_run`
    (`hires.compile_hire`), so whoever starts that run early, or stops its
    goal, takes the retry with it. Left armed it ran the lead a second time:
    beside the run a freed slot had just started, or minutes after the person
    pressed Stop. Answers how many were armed."""
    ids = [i for i in dict.fromkeys(scheduled_task_ids or ()) if i]
    if not ids:
        return 0
    from core.database import ScheduledTask
    armed = db.query(ScheduledTask).filter(ScheduledTask.id.in_(ids),
                                           ScheduledTask.deferred_until.isnot(None)).all()
    for st in armed:
        st.next_run = st.deferred_until = st.defer_reason = None
    if armed:
        db.flush()
    return len(armed)


DONE_NO_RUN = "“{title}” is done, so {name} did not run on it again."
STOPPED_NO_RUN = "You stopped “{title}”, so {name} did not run on it. Run it again from its board."


def held(db, hire) -> Optional[str]:
    """Why a run of this hire must not start now, or `None`: the Apollo task
    it works on is done, or the person stopped it and has not said to run it
    again. Every start they ask for sets the task Working first (`prepare`),
    so a run that finds either was started by something stale: a retry left
    over from before the Stop, the fleet's next run in the moment it was
    pressed. `None` for a hire that works on no Apollo task."""
    task = apollo_task_for_hire(db, getattr(hire, "id", None))
    if task is None:
        return None
    name = getattr(hire, "name", None) or "its lead"
    if task.state == "done":
        return DONE_NO_RUN.format(title=task.title, name=name)
    if _person_stopped(task):
        return STOPPED_NO_RUN.format(title=task.title, name=name)
    return None


def attempts(db, task) -> Dict[str, Any]:
    """A bounded view of the lead's records, never a judgement of Done.

    Do not return step contents, error strings, prompts, reasoning or
    carry-forward notes. A report is the lead's own claim, not verification.
    """
    from core.database import ScheduledTask, TaskRun
    ids = run_task_ids(db, task)
    limit = 10
    rows = (db.query(TaskRun).join(ScheduledTask, ScheduledTask.id == TaskRun.task_id)
            .filter(ScheduledTask.owner == task.owner, ScheduledTask.id.in_(ids))
            .order_by(TaskRun.started_at.desc(), TaskRun.id.desc()).limit(limit + 1).all()) if ids else []
    items = []
    for run in rows[:limit]:
        recorded = [s for s in V.kept_steps(run.steps) if isinstance(s, dict) and s.get("kind") == "tool"]
        report = ""
        if run.status == "success" and not T.held_back(task):
            section, _ = V.last_words(run.result, None)
            if section:
                report = _first_line(V.answer_in(section, task.title), 300)
        items.append({
            "run_id": run.id, "status": run.status,
            "started_at": run.started_at.isoformat() + "Z" if run.started_at else None,
            "finished_at": run.finished_at.isoformat() + "Z" if run.finished_at else None,
            "calls": len(recorded), "failed": sum(1 for s in recorded if s.get("status") == "error"),
            "blocked": sum(1 for s in recorded if s.get("status") == "blocked"),
            "report": report,
        })
    return {"task_id": task.id, "attempts": items, "older_omitted": len(rows) > limit}


def run_now(db, task, *, current_revision: bool = False) -> Dict[str, Any]:
    """Where this task's lead's run is, read from the run table:

      * `going` / `queued` — a run is under way, or in line;
      * `asking` — it is parked on an approval card (the board's Needs you);
      * `deferred` — it came up against the install's limit on agent runs at
        once and is waiting for room;
      * `ended` — the last run is over (its `ended` says how, `words` why);
      * `none` — there has been no run.
    """
    from core.database import ScheduledTask, TaskRun
    ids = run_task_ids(db, task)
    if not ids:
        return {"status": "none", "run_id": None, "run_task_id": None, "words": ""}
    query = db.query(TaskRun).filter(TaskRun.task_id.in_(ids))
    # The scheduler still needs the last result for settlement. The board
    # must never present it as a revision that has yet to start.
    if current_revision:
        since = _revision_at(db, task)
        if since is not None:
            query = query.filter(TaskRun.started_at >= since)
    rows = query.order_by(TaskRun.started_at.desc()).limit(12).all()

    def out(status, run, words="", **more):
        return {"status": status, "run_id": getattr(run, "id", None),
                "run_task_id": getattr(run, "task_id", None) or ids[0],
                "words": words, **more}
    for wanted, status in (("running", "going"), ("queued", "queued"), ("waiting", "asking")):
        for r in rows:
            if r.status == wanted:
                return out(status, r, _first_line(r.result, 200) if wanted == "waiting" else "")
    st = db.query(ScheduledTask).filter(ScheduledTask.id == ids[0]).first()
    if st is not None and getattr(st, "deferred_until", None) is not None:
        return out("deferred", None, _first_line(getattr(st, "defer_reason", "") or "", 240)
                   or "It is waiting for room to run.")
    if not rows:
        return out("none", None)
    # The last run is the one that ended last, not the one that started last.
    # A run that parks on a card keeps its start time when it is resumed, so
    # a start refused while it was parked (a `skipped` row) started after it
    # and ended before it: read by start time, that row hid the run that
    # went on to report (`settle`, which then failed a goal that was owed
    # its next run). A row with no end time is placed by its start.
    last = max(rows, key=lambda r: r.finished_at or r.started_at or datetime.min)
    return out("ended", last, _first_line(last.error or last.result or "", 200), ended=last.status)


def waiting_for_room(db, *, limit: int = 4) -> List[str]:
    """The scheduled runs of goals that were put off for room (the install's
    limit on agent runs at once) and can start now, oldest first. A lead's run
    is a person's (they pressed go and are watching), so it starts when a slot
    frees rather than when Pantheon is next idle."""
    from core.database import ApolloTask, ScheduledTask
    from src.agents.runtime import agent_runs_running, max_concurrent
    free = max_concurrent() - agent_runs_running(db)
    if free <= 0:
        return []
    out: List[str] = []
    rows = (db.query(ApolloTask).filter(ApolloTask.state == "working", ApolloTask.hire_id.isnot(None))
            .order_by(ApolloTask.updated_at).limit(50).all())
    for t in rows:
        now = run_now(db, t)
        if now["status"] != "deferred":
            continue
        out.append(now["run_task_id"])
        if len(out) >= min(free, limit):
            break
    return out


def working_run_tasks(db, *, limit: int = 200) -> List[str]:
    """The scheduled runs behind every task that reads Working, or Waiting on
    its team, for the scheduler to `settle` when it starts: a run the last
    process was holding is gone, and its goal would read so for ever."""
    from core.database import ApolloTask
    out: List[str] = []
    rows = (db.query(ApolloTask).filter(ApolloTask.state.in_(("working", "waiting")),
                                        ApolloTask.hire_id.isnot(None))
            .order_by(ApolloTask.updated_at).limit(limit).all())
    for t in rows:
        out += run_task_ids(db, t)[:1]
    return list(dict.fromkeys(out))


def settle(db, scheduled_task_id: Optional[str], *,
           post: Optional[Callable[[str, str, Dict[str, Any]], None]] = None,
           patient: bool = True) -> Dict[str, Any]:
    """A moment after a lead's run let go: make the goal say what is true.

    A goal that reads Working with a run going, in line, or about to be
    started again is left alone. One whose run is parked on a card, or put off
    for room, says so (`progress.note`; the board shows it). One whose run is
    over and that nothing moved — it was stopped, refused, timed out, or the
    server restarted under it — asks the person, with the reason, instead of
    reading Working with nothing happening.

    **About to be started again.** A goal whose last run reported and that
    reads Working is owed its next run: its team reported back, or the person
    answered while it was still talking, and that run starts once the one
    that reported has let go of its slot (`TaskScheduler._start_apollo_after`).
    Nothing in the run table says so in between. Asked then, the goal said
    "It ended without a report" and went back to the person under a lead that
    ran a moment later, with that run's report thrown away. It is asked again
    instead (`START_OWED_AGAIN`), while the caller is `patient`: the scheduler
    is for as long as that start can take, and is not once it knows the start
    was refused or that the server restarted since. The same wait covers a
    person restarting a stopped goal, only while the exact aborted attempt
    they restarted is still the latest run.

    Answers `{"start": [scheduled runs to start now], "again": seconds or
    None}`: `again` when it should be asked once more (a run put off for
    room, a next run on its way). Nothing for a run that is not an Apollo
    goal's."""
    from src.agents import hires as H
    from core.database import ApolloTask
    hire = H.hire_for_task(db, scheduled_task_id)
    task = apollo_task_for_hire(db, getattr(hire, "id", None))
    if task is None:
        return {"start": [], "again": None}
    restarted: List[str] = []      # a lead sent back to its plan (`report_failed`)
    why, again = _settlement(db, task, patient)
    if why:
        # Stop can disarm a deferred start between reading Working and
        # looking up the run. Claim only this lead's still-active goal
        # until its failure is recorded. A no-op write locks it on SQLite
        # too. Recheck once under that lock, even on the last scheduler
        # pass: an edit can leave a real failure to report.
        current = db.query(ApolloTask).filter(
            ApolloTask.id == task.id, ApolloTask.owner == task.owner, ApolloTask.hire_id == hire.id,
            ApolloTask.state.in_(("working", "waiting")),
        ).update({ApolloTask.updated_at: ApolloTask.updated_at}, synchronize_session=False)
        if current:
            db.expire_all()
            why, again = _settlement(db, task, patient)
            if why:
                report_failed(db, scheduled_task_id, why, post=post, starts=restarted)
    db.commit()
    return {"start": restarted + [r for r in waiting_for_room(db) if r not in restarted],
            "again": again}


def _settlement(db, task, patient):
    """Return a possible failure and the delay before another check."""
    from src.apollo import progress as P
    again = None
    if task.state == "working":
        now = run_now(db, task)
        if now["status"] in ("going", "queued"):
            P.note(db, task, None)
        elif now["status"] == "asking":
            P.note(db, task, "Waiting for your OK.")
        elif now["status"] == "deferred":
            P.note(db, task, now["words"])
            again = SETTLE_AGAIN_SECONDS
        else:
            owed = (now["status"] == "ended" and bool(now["run_id"])
                    and (now["run_id"] == P.landed_run(db, task)
                         or (now.get("ended") == "aborted" and now["run_id"] == task.restart_after_run)))
            P.note(db, task, None)
            if owed and patient:
                again = START_OWED_AGAIN
            else:
                if now["status"] == "none":
                    why = "It never started."
                elif owed:
                    why = "Its next run never started."
                elif now.get("ended") == "success":
                    why = "It ended without a report."
                else:
                    why = now["words"] or "It stopped before it said why."
                return why, None
    elif task.state == "waiting":
        # A lead that handed work on and waits on its team. Its teammate's
        # report starts it again (`fleet._done`), unless its own run was still
        # going then, which leaves the report for that run to find when it
        # lands. A run that then ends without landing (its card was denied, it
        # ran out of time, the server restarted) left the goal Waiting on a
        # team that had finished, for ever, with nothing to start it.
        now = run_now(db, task)
        if now["status"] == "asking":
            P.note(db, task, "Waiting for your OK.")
        else:
            P.note(db, task, None)
            if (now["status"] == "ended" and now.get("ended") != "success"
                    and not _team_still_open(db, task)):
                return now["words"] or "It stopped before it said why.", None
    else:
        P.note(db, task, None)
    return None, again


def _team_still_open(db, task) -> bool:
    """Whether any task under this one is not done yet."""
    from src.apollo import fleet as F
    queue = list(F.children(db, task.owner, task))
    while queue:
        t = queue.pop(0)
        if t.state != "done":
            return True
        queue.extend(F.children(db, task.owner, t))
    return False


def phase_now(db, task, scheduler=None) -> Optional[Dict[str, Any]]:
    """What the model on `task`'s lead's run is doing right now (`apollo.watch`):
    reading its prompt, writing, a tool. None when no run of it is going in
    this process. Read from the run's own state, never by asking a model."""
    if scheduler is None:
        return None
    now = run_now(db, task)
    if now["status"] != "going" or not now["run_id"]:
        return None
    try:
        return (scheduler.run_live(now["run_id"]) or {}).get("phase") or None
    except Exception:
        return None


def live(db, task, scheduler=None, *, whole: bool = False) -> Dict[str, Any]:
    """The board's view of a task's run right now: where it is (`run_now`),
    what it is saying and doing if it is going in this process, and the last
    steps it took if it is not.

    `whole`: every step the run's log holds, each as the log holds it (all
    lines of the call and of its output), for a reader that judges what ran
    rather than draws it (`scripts/apollo_goal_suite.py`)."""
    import json as _json
    from core.database import TaskRun
    now = run_now(db, task, current_revision=True)
    out: Dict[str, Any] = {"status": now["status"], "run_id": now["run_id"],
                           "run_task_id": now["run_task_id"], "words": now["words"],
                           "ended": now.get("ended"), "saying": "", "thinking": False,
                           "streamed_tokens": 0, "model": None, "steps": []}
    seen: Dict[str, Any] = {}
    if scheduler is not None and now["run_id"]:
        try:
            seen = scheduler.run_live(now["run_id"]) or {}
        except Exception:
            seen = {}
    steps = seen.get("steps")
    if steps is None and now["run_id"]:
        row = db.query(TaskRun).filter(TaskRun.id == now["run_id"]).first()
        try:
            steps = _json.loads(row.steps) if row is not None and row.steps else []
        except (TypeError, ValueError):
            steps = []
        out["model"] = getattr(row, "model", None)
    out.update({k: seen[k] for k in ("saying", "thinking", "streamed_tokens", "model", "phase")
                if seen.get(k)})
    shown = list(steps or []) if whole else (steps or [])[-STEPS_SHOWN:]
    out["steps"] = [_step_words(s, whole=whole) for s in shown if isinstance(s, dict)]
    return out


STEPS_SHOWN = 12


def _step_words(step: Dict[str, Any], *, whole: bool = False) -> Dict[str, Any]:
    """One step of a run for the board: what was used, on what, how it went.
    One line of each, or with `whole` the text as the run's log holds it."""
    def words(value: Any) -> str:
        return str(value or "") if whole else _first_line(value or "", 160)
    return {"tool": str(step.get("tool") or step.get("kind") or ""),
            "detail": words(step.get("detail")),
            "status": str(step.get("status") or ""),
            "output": words(step.get("output"))}


STOPPED = "You stopped it. Run it again?"


def _tree(db, owner: str, task):
    from src.apollo import fleet as F
    queue = [task]
    while queue:
        t = queue.pop(0)
        yield t
        queue.extend(F.children(db, owner, t))


def open_under(db, owner: str, task) -> List[Any]:
    """`task` and every task under it that isn't done, the goal first."""
    return [t for t in _tree(db, owner, task) if t.state != "done"]


def team_at_rest(db, task) -> bool:
    """Mark done closes tasks before cancellation reaches the scheduler.
    Even a parked approval from that team must finish before a revision."""
    from core.database import AgentHireTask, TASK_RUN_IN_FLIGHT_STATUSES, TaskRun
    hires = []
    for member in _tree(db, task.owner, task):
        if member.state != "done":
            return False
        if member.hire_id:
            hires.append(member.hire_id)
    return db.query(TaskRun.id).join(AgentHireTask, AgentHireTask.task_id == TaskRun.task_id).filter(
        AgentHireTask.hire_id.in_(hires), TaskRun.status.in_(TASK_RUN_IN_FLIGHT_STATUSES),
    ).first() is None


def stopped(db, owner: str, task_id: Any) -> Dict[str, Any]:
    """The person pressed Stop on a goal. Its runs are the caller's to stop
    (`TaskScheduler.stop_task`, one per id in `runs`); this says so on the
    goal and on every open task under it, so none of them reads Working."""
    from src.apollo import progress as P
    task = T.get(db, owner, task_id)
    if task.state == "done":
        raise ApolloRefused("That task is done.", 409)
    ids: List[str] = []
    for t in open_under(db, owner, task):
        ids += run_task_ids(db, t)
        P.note(db, t, None)
        T.set_state(t, "needs_you", question=STOPPED, next_step=None)
    # A run of theirs that was put off for room has no run to stop, only the
    # scheduler's retry in two minutes: that goes too, or it ran after the Stop.
    disarm(db, ids)
    db.flush()
    return {"task": task, "runs": list(dict.fromkeys(ids))}


CLOSED_WITH = "Closed when {who} marked “{title}” done."


MARKED_BY = "(Marked done by "
MARKED_WITH_OPEN = "{by} marked it done with {left} of {of} steps of its plan open: {steps}."
MARKED_NO_REPORT = "Marked done. Its lead left no report."


def marked_done(db, owner: str, task_id: Any, fields: Dict[str, Any], *,
                by: Optional[str] = None) -> Dict[str, Any]:
    """The person marked a task done (the board's and the pane's Mark done),
    or Apollo did in its chat (`by`, its name; the `apollo` tool's
    `update_task`).

    It was one row's state and nothing else, so the fleet never heard:

      * a teammate marked done left the goal above it Waiting on its team for
        ever, with no report logged and nothing to start its lead;
      * a goal marked done left the teammates under it open, still asking
        (after a Stop) or still running.

    Now everything open under the task is closed with it and its runs are the
    caller's to stop (`stop`: scheduled runs, going, in line, parked on a
    card, or put off for room, which is disarmed here). A teammate's task
    reports up through the fleet's own finish (`fleet._done`), in words that
    say the person closed it, and `start` names the runs that follows: the
    lead above it, once all its team is done.

    Answers `{"task", "stop": [scheduled runs], "start": [scheduled runs]}`."""
    from src.apollo import fleet as F
    from src.apollo import progress as P
    task = T.get(db, owner, task_id)
    was_open = task.state != "done"
    under = open_under(db, owner, task)
    stop: List[str] = []
    for t in under:
        stop += run_task_ids(db, t)
    if "outcome" in fields and model_gave_nothing(fields.get("outcome")):
        # Mark done keeps the lead's last words as the outcome; where those
        # were only Pantheon's "(no output)", the goal says what happened
        # instead (the owner's test, 2026-12-04: a goal read Done "(no output)").
        fields = {**fields, "outcome": MARKED_NO_REPORT}
    task = T.update(db, owner, task_id, fields)
    for t in under:
        P.note(db, t, None)
        if t is task:
            continue
        T.set_state(t, "done", outcome=CLOSED_WITH.format(who=by or "you", title=task.title)[:T.LINE_MAX],
                    next_step=None)
        link = F.link_of(db, t.id)
        if link is not None:
            link.stage = "done"
    disarm(db, stop)
    if by and was_open:
        # A model's word that it is done, not the person's: what its plan
        # still held says so beside it.
        open_steps, of = P.left(db, task)
        if open_steps:
            left_open = MARKED_WITH_OPEN.format(by=by, left=len(open_steps), of=of,
                                                steps="; ".join(_short(s, 80) for s in open_steps[:4]))
            said = _short(task.outcome or "", max(0, T.LINE_MAX - len(left_open) - 1))
            task.outcome = f"{said} {left_open}".strip()[:T.LINE_MAX]
    start: List[str] = []
    link = F.link_of(db, task.id)
    if was_open and link is not None and task.parent_id:
        outcome = task.outcome or "Marked done."
        # A review marked done is a pass: the work it reviewed counts.
        report = (("Verdict: pass\n" if link.via == "review" else "")
                  + f"{MARKED_BY}{by or owner}; its lead did not report this.)\n\n{outcome}")
        moved = F._done(db, task, link, report, outcome)
        db.flush()
        start = prepare_all(db, owner, moved.get("start") or [])
    db.flush()
    return {"task": task, "stop": list(dict.fromkeys(stop)), "start": start}
