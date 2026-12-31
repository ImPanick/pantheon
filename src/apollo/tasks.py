# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's tasks: one goal or errand each, as its own record (settled call 3).

A task has a state the person can read at a glance and the server enforces:

  * `working`   — someone (Apollo or the lead agent) is on it;
  * `needs_you` — it is stuck on exactly one question only the person can answer;
  * `waiting`   — it waits on someone or something else;
  * `done`      — finished, with its outcome in a line.

`needs_you` always carries its question and nothing else does: a task can't be
stuck on nothing, and an answered question doesn't linger. Every function
takes the owner, and another person's task is "not found", never "forbidden",
so its existence isn't told either.

A task lives in one space (`space_id`, None for the top layer). `list_for`
reads one space, the spaces a `Scope` may read, or, by default, every space
but those inside an airgap's edge (`src.apollo.spaces`).
"""

from __future__ import annotations

import uuid
from typing import Any, Dict, List, Optional

from src import vm_request
from src.apollo import budget as B
from src.apollo.errors import ApolloRefused
from src.utc_clock import utcnow_naive  # `B2173`: the one clock

STATES = ("working", "needs_you", "waiting", "done")
STATE_WORDS = {"working": "Working", "needs_you": "Needs you", "waiting": "Waiting", "done": "Done"}
TITLE_MAX = 120
BRIEF_MAX = 8000
LINE_MAX = 600
KIND_MAX = 60
STARTERS = ("person", "apollo")
#: Why a task waits on the person. The owner's Keystone test (2026-12-05):
#: "Waiting on you" should only ever be an agent needing more information, or
#: his authority over a decision flagged as potentially destructive or
#: design-shifting (a stray from the goal's original intent). Everything else
#: the lead decides itself (`runs.keep_going`). `run_stopped` is Pantheon's own:
#: the model or the run itself stopped, which no lead can fix.
ASK_KINDS = {"needs_info": "Needs more to go on", "destructive": "Potentially destructive",
             "design_shift": "Design shift", "run_stopped": "Run stopped"}
LEAD_ASK_KINDS = ("needs_info", "destructive", "design_shift")


def _line(value: Any, limit: int, what: str, *, required: bool = False) -> Optional[str]:
    words = " ".join(str(value or "").split())
    if not words:
        if required:
            raise ApolloRefused(f"{what} needs some words.")
        return None
    if len(words) > limit:
        raise ApolloRefused(f"{what} is {limit} characters at most.")
    return words


def _brief(value: Any) -> Optional[str]:
    text = str(value or "").strip()
    if not text:
        return None
    if len(text) > BRIEF_MAX:
        raise ApolloRefused(f"A brief is {BRIEF_MAX} characters at most.")
    return text


def get(db, owner: str, task_id: Any):
    from core.database import ApolloTask
    task = db.query(ApolloTask).filter(ApolloTask.id == str(task_id or ""),
                                       ApolloTask.owner == owner).first()
    if task is None:
        raise ApolloRefused("That task isn't one of yours.", 404)
    return task


def create(db, owner: str, *, title: Any, brief: Any = None, kind: Any = None,
           parent_id: Any = None, lead_agent: Any = None, budget_tokens: Any = None,
           started_by: str = "person", pick=None, space_id: Any = None, lead: Any = None,
           labels: Any = None):
    """A new task for `owner`. Its lead is the saved agent named, if it exists
    for this person, or else one Apollo writes for this goal
    (`goal_lead.write`, from `lead`: {name, role, steps, tools}). The owner's
    direction, 2026-11-24: leads are made per goal, "not individual bots
    assigned off rip". `pick(owner, text)` stands in for the writer (tests).
    When no lead can be written the task still starts, led by Apollo.

    `B2429`. A goal made inside a labeled Apollo run, under a labeled parent,
    or with *labels* (label keys) carries those labels: it gets its own
    labeled chat, which its lead's runs write into, its brief and reports are
    sealed under that chat's key, and a lead Apollo writes for it is written
    from its title alone, so the brief never lands in a plain agent file."""
    from core.database import ApolloTask
    if not owner:
        raise ApolloRefused("Tasks belong to a signed-in person.", 403)
    if started_by not in STARTERS:
        raise ApolloRefused("A task is started by the person or by Apollo.")
    title = _line(title, TITLE_MAX, "A task's title", required=True)
    brief = _brief(brief)
    kind = _line(kind, KIND_MAX, "A kind of work")
    from src.apollo import spaces as S
    space = S.resolve(db, owner, space_id)
    parent = get(db, owner, parent_id) if parent_id else None
    if parent is not None and (parent.space_id or None) != space:
        raise ApolloRefused("A sub-task lives in its parent's space.", 409)
    tokens = B.check_person_budget(budget_tokens)
    from src.apollo import label_scope as LS
    from src.label_policy import canonical_set, parse_set
    label_set = LS.goal_labels(parent.label_set if parent is not None else None)
    asked = [str(k) for k in (labels or []) if k]
    if asked:
        label_set = canonical_set(set(parse_set(label_set)) | set(asked))
    if parent is not None and (label_set or None) != (parent.label_set or None):
        # A teammate's report lands on the goal above it: a goal can't hand
        # labeled work to one that doesn't hold the same labels (no write down).
        raise ApolloRefused("This work carries labels its parent goal doesn't, so it can't be "
                            "handed on under that goal. Start it as a goal of its own.", 409)
    task_id = str(uuid.uuid4())
    spec = lead
    lead = None
    note = None
    if lead_agent:
        from src.agents.catalogue import get_agent
        manifest = get_agent(owner, str(lead_agent).strip())
        if manifest is None:
            raise ApolloRefused("There's no agent by that name in your roster.", 404)
        lead = manifest.id
    else:
        if pick is None:
            from src.apollo import goal_lead

            def pick(_owner, _text):
                m = goal_lead.write(_owner, task_id, title=title,
                                    brief=None if label_set else brief,
                                    spec=None if label_set else spec)
                return {"id": m.id} if m is not None else None
        found = pick(owner, " ".join(x for x in (title, kind or "",
                                                 "" if label_set else brief or "") if x))
        if found:
            lead = found["id"]
        else:
            note = "No lead could be written for this yet, so Apollo leads it."
    chat = None
    if label_set:
        try:
            chat_sid = S.chat_for(db, owner, space)
        except ApolloRefused:
            chat_sid = None
        from core.database import Session as DbSession
        home = db.query(DbSession).filter(DbSession.id == chat_sid).first() if chat_sid else None
        try:
            chat = LS.make_goal_chat(db, owner, label_set, name=title[:TITLE_MAX],
                                     endpoint_url=getattr(home, "endpoint_url", None),
                                     model=getattr(home, "model", None))
        except LS.LabelReachRefused as refused:
            raise ApolloRefused(refused.sentence, refused.status)
    task = ApolloTask(id=task_id, owner=owner, space_id=space, label_set=label_set,
                      session_id=chat,
                      title=title, brief=brief, kind=kind,
                      parent_id=parent.id if parent else None, state="working",
                      lead_agent=lead, budget_tokens=tokens, spent_tokens=0,
                      started_by=started_by, next_step=note)
    db.add(task)
    db.flush()
    from src.apollo.passback import goal_made
    goal_made(db, owner, task.id)     # `B3010`: taken back, the message takes this goal with it
    return task


def _in_spaces(q, db, owner: str, space: Any):
    """Filter a task query to a space: `ALL` (every space but the sealed ones),
    a list of space ids (None is the top layer), or one space id / None."""
    from core.database import ApolloTask
    from src.apollo import spaces as S
    if space == S.ALL:
        sealed = S.sealed_ids(db, owner)
        return q.filter((ApolloTask.space_id.is_(None)) | (ApolloTask.space_id.notin_(sealed))) if sealed else q
    ids = list(space) if isinstance(space, (list, tuple, set)) else [space]
    named = [i for i in ids if i]
    if None in ids and named:
        return q.filter((ApolloTask.space_id.is_(None)) | (ApolloTask.space_id.in_(named)))
    if None in ids:
        return q.filter(ApolloTask.space_id.is_(None))
    return q.filter(ApolloTask.space_id.in_(named))


def list_for(db, owner: str, *, state: Optional[str] = None, include_done: bool = True,
             parent_id: Optional[str] = None, limit: int = 50, space: Any = "all",
             cleared: Any = None) -> List[Any]:
    """The owner's tasks. `B2429`: a list a model reads (the default) leaves
    out labeled goals the run in progress may not see (`label_scope.visible`);
    the person's own pane passes ``cleared="*"`` and sees every one."""
    from core.database import ApolloTask
    q = _in_spaces(db.query(ApolloTask).filter(ApolloTask.owner == owner), db, owner, space)
    if state:
        if state not in STATES:
            raise ApolloRefused("A task is working, needs you, waiting or done.")
        q = q.filter(ApolloTask.state == state)
    elif not include_done:
        q = q.filter(ApolloTask.state != "done")
    if parent_id:
        q = q.filter(ApolloTask.parent_id == parent_id)
    rows = q.order_by(ApolloTask.updated_at.desc()).limit(max(1, min(int(limit), 500))).all()
    if cleared == "*":
        return rows
    from src.apollo import label_scope as LS
    return [t for t in rows if LS.visible(t.label_set)]


def set_state(task, state: str, *, question: Any = None, next_step: Any = ...,
              outcome: Any = ..., ask: Any = None):
    """Move `task` to `state`. `needs_you` takes the one question, and `ask`
    says why it is asking (`ASK_KINDS`); any other state clears both. `done`
    keeps an outcome line."""
    if state not in STATES:
        raise ApolloRefused("A task is working, needs you, waiting or done.")
    if state == "needs_you":
        task.question = _line(question, LINE_MAX, "The question", required=True)
        task.ask_kind = ask if ask in ASK_KINDS else None
    else:
        task.question = None
        task.ask_kind = None
    if next_step is not ...:
        task.next_step = _line(next_step, LINE_MAX, "A next step")
    if outcome is not ...:
        task.outcome = _line(outcome, LINE_MAX, "An outcome")
    task.state = state
    if state != "working":
        task.restart_after_run = task.restart_id = None
    if state == "done":
        # Kept when the task is opened again: what counts as work on it then
        # is what ran since (`runs.goal_steps`).
        task.done_at = utcnow_naive()
    task.updated_at = utcnow_naive()
    return task


def update(db, owner: str, task_id: Any, fields: Dict[str, Any]):
    """The person's edits: title, brief, kind, lead, budget, next step, state,
    and the space it lives in (its sub-tasks move with it)."""
    task = get(db, owner, task_id)
    fields = fields if isinstance(fields, dict) else {}
    unknown = set(fields) - {"title", "brief", "kind", "lead_agent", "budget_tokens",
                             "next_step", "state", "question", "outcome", "space_id"}
    if unknown:
        raise ApolloRefused(f"A task has no {sorted(unknown)[0]} to change.")
    if "title" in fields:
        task.title = _line(fields["title"], TITLE_MAX, "A task's title", required=True)
    if "brief" in fields:
        task.brief = _brief(fields["brief"])
    if "kind" in fields:
        task.kind = _line(fields["kind"], KIND_MAX, "A kind of work")
    if "lead_agent" in fields:
        if fields["lead_agent"]:
            from src.agents.catalogue import get_agent
            manifest = get_agent(owner, str(fields["lead_agent"]).strip())
            if manifest is None:
                raise ApolloRefused("There's no agent by that name in your roster.", 404)
            task.lead_agent = manifest.id
        else:
            task.lead_agent = None
    if "budget_tokens" in fields:
        task.budget_tokens = B.check_person_budget(fields["budget_tokens"])
    if "space_id" in fields:
        move(db, owner, task, fields["space_id"])
    if "state" in fields:
        set_state(task, fields["state"], question=fields.get("question"),
                  next_step=fields.get("next_step", ...), outcome=fields.get("outcome", ...))
    else:
        if "next_step" in fields:
            task.next_step = _line(fields["next_step"], LINE_MAX, "A next step")
        if "outcome" in fields:
            task.outcome = _line(fields["outcome"], LINE_MAX, "An outcome")
    task.updated_at = utcnow_naive()
    db.flush()
    return task


def revise(db, owner: str, task_id: str, words: Any, expected_updated_at: Optional[str]):
    """Append the person's change to this goal's own brief, once.

    Keep done_at as the evidence boundary. The previous result and plan
    remain in their run. Starting still uses the goal's lead, space, model,
    permissions and cumulative budget through the usual start path.
    """
    from core.database import AgentHire, ApolloTask
    from src.apollo import fleet, runs
    task = get(db, owner, task_id)
    change = _line(words, LINE_MAX, "The revision", required=True)
    stale = ApolloRefused("This goal changed. Review its latest result before revising it.", 409)
    if (task.state != "done" or not task.done_at or not task.updated_at
            or expected_updated_at != task.updated_at.isoformat() + "Z"):
        raise stale
    if task.parent_id or not task.lead_agent or not task.hire_id or held_back(task):
        raise ApolloRefused("Open a completed goal with its own lead to request a revision.", 409)
    # A changed lead would retire the old hire and its scheduler history.
    # Only the original lead may revise this result in place.
    hired = db.query(AgentHire.id).filter(
        AgentHire.id == task.hire_id, AgentHire.owner == owner, AgentHire.agent_id == task.lead_agent,
    ).first()
    if not hired:
        raise ApolloRefused("This goal’s lead changed. Its previous runs are still available.", 409)
    if runs.run_now(db, task)["status"] != "ended" or not runs.team_at_rest(db, task):
        raise ApolloRefused("Wait for the previous run to finish before requesting a revision.", 409)
    brief = _brief(f"{task.brief or task.title}\n\nRequested revision: {change}")
    # Competing tabs can have read the very same completed version. Only
    # the writer still matching it may prepare work in this transaction.
    matched = db.query(ApolloTask).filter(
        ApolloTask.id == task.id, ApolloTask.owner == owner, ApolloTask.state == "done",
        ApolloTask.updated_at == task.updated_at,
    ).update({ApolloTask.updated_at: utcnow_naive()}, synchronize_session=False)
    if not matched:
        raise stale
    # This includes outcomes chosen by the person, which no report can
    # reconstruct. Use the goal's sealed log. A revision is never a report
    # from a teammate and cannot be fed back as one.
    version = task.updated_at.isoformat() + "Z"
    fleet.log(db, owner, task, "revision", f"{task.outcome or 'Marked done.'}\nSaved version {version}",
              from_agent=fleet.PERSON, to_agent=task.lead_agent)
    task.brief = brief
    # A previous checklist and answer belong to the old run. Keep the
    # recorded attempts, cumulative charges and completion boundary.
    from src.apollo import progress
    current = progress.row(db, task.id)
    if current is not None:
        current.plan = current.plan_at = current.note = None
        current.said = current.asked = None
        current.said_read = False
    set_state(task, "working", next_step=change, outcome=None)
    db.flush()
    return task


def move(db, owner: str, task, space_id: Any) -> None:
    """Move a top-level task, and every sub-task under it, to another space."""
    from core.database import ApolloTask
    from src.apollo import spaces as S
    if task.parent_id:
        raise ApolloRefused("A sub-task moves with its parent.", 409)
    to = S.resolve(db, owner, space_id)
    if to != task.space_id:
        task.handed_to_id = None     # `B2567`: a hand-off belongs to the group space it was made in
    todo, seen = [task], set()
    while todo:
        t = todo.pop()
        if t.id in seen:
            continue
        seen.add(t.id)
        t.space_id = to
        todo.extend(db.query(ApolloTask).filter(ApolloTask.owner == owner,
                                                ApolloTask.parent_id == t.id).all())
    db.flush()


def answer(db, owner: str, task_id: Any, words: Any, *, beside: str = ""):
    """The person answers the task's question. It goes back to working, and the
    answer is kept as its next step until the lead picks it up. `beside` is a
    line of Pantheon's for the lead alone: a part of it that Apollo has (`B3010`)."""
    task = get(db, owner, task_id)
    if task.state != "needs_you":
        raise ApolloRefused("That task isn't waiting on an answer from you.", 409)
    said = _line(words, LINE_MAX, "Your answer", required=True)
    from src.apollo import fleet as F
    from src.apollo import progress as P
    aside = f"\n\n({beside})" if beside else ""
    moved = F.answered(db, task, said)      # a delegate's work, put to the person for review
    if moved is not None:
        if aside and moved["run_this"]:
            P.say(db, task, f"{P.row(db, task.id).said}{aside}")
        task._fleet_moved = moved           # read by the caller: what to run next
        return task
    asked = task.question
    set_state(task, "working", next_step=f"You answered “{asked}”: {said}")
    # Kept for the lead's next run. The next step above is a line for the
    # board, and starting the run writes over it (`runs.prepare`), so the lead
    # used to run again without ever being told what the person said.
    #
    # The question is the lead's own writing, perhaps after it read a page,
    # so it is kept apart from the answer: the answer reaches the next run as
    # the person's, the question as outside content (`runs.apollo_plan_parts`).
    P.say(db, task, f"I answered: {said}{aside}", asked=asked)
    db.flush()
    return task


def status(db, owner: str, space: Any = "all") -> Dict[str, Any]:
    """What Apollo is doing now, for the pane header: Needs you, Working on N,
    Idle. Sealed spaces aren't counted in the All view; `sealed_needs_you`
    says only that something behind an airgap waits on the person."""
    from sqlalchemy import func

    from core.database import ApolloTask
    from src.apollo import spaces as S
    q = _in_spaces(db.query(ApolloTask.state, func.count(ApolloTask.id))
                   .filter(ApolloTask.owner == owner), db, owner, space)
    counts = dict(q.group_by(ApolloTask.state).all())
    sealed_needs = False
    if space == S.ALL:
        sealed = S.sealed_ids(db, owner)
        sealed_needs = bool(sealed and db.query(ApolloTask.id).filter(
            ApolloTask.owner == owner, ApolloTask.space_id.in_(sealed),
            ApolloTask.state == "needs_you").first())
    needs = int(counts.get("needs_you", 0))
    working = int(counts.get("working", 0))
    waiting = int(counts.get("waiting", 0))
    if needs:
        state, words = "needs_you", "Needs you" if needs == 1 else f"Needs you on {needs}"
    elif working:
        state, words = "working", f"Working on {working}"
    else:
        state, words = "idle", "Idle"
    return {"state": state, "words": words,
            "counts": {s: int(counts.get(s, 0)) for s in STATES}, "waiting": waiting,
            "sealed_needs_you": sealed_needs}


#: A labeled goal's words: sealed at rest, and left out of what a model reads
#: until the run holds the goal's labels (`held_back`, `label_scope.open_goal`).
SEALED_FIELDS = ("brief", "next_step", "question", "outcome")


def held_back(task) -> bool:
    """Whether a labeled goal's words are kept from the run in progress: it
    does not hold the goal's labels (yet). Outside any run (the person's
    own pane) nothing is held back."""
    if not getattr(task, "label_set", None):
        return False
    from src.apollo import label_scope as LS
    s = LS.current()
    return s is not None and not s.holds(task.label_set)


def _labels_of(task) -> List[Dict[str, Any]]:
    if not getattr(task, "label_set", None):
        return []
    try:
        from sqlalchemy.orm import object_session
        from src.chat_labels import describe
        info = describe(object_session(task), task.label_set) or {}
        return [{"key": x["key"], "name": x["name"], "color_token": x.get("color_token")}
                for x in info.get("labels") or []]
    except Exception:  # noqa: BLE001 — a detached row: its keys still name its labels
        from src.label_policy import parse_set
        return [{"key": k, "name": k.replace("_", " ").title(), "color_token": None}
                for k in parse_set(task.label_set)]


def to_dict(task, *, budget_cap: Optional[int] = None) -> Dict[str, Any]:
    def iso(d):
        return d.isoformat() + "Z" if d else None
    out = _to_dict(task, budget_cap=budget_cap, iso=iso)
    if held_back(task):
        # `B2429`: a model sees that the goal is there, under which labels,
        # and not its words, until it opens the goal under those labels.
        for f in SEALED_FIELDS:
            out[f] = None
        out["held_back"] = True
    return out


def _to_dict(task, *, budget_cap, iso) -> Dict[str, Any]:
    return {
        "id": task.id, "title": task.title, "brief": task.brief, "kind": task.kind,
        "state": task.state, "state_words": STATE_WORDS.get(task.state, task.state),
        "next_step": task.next_step, "question": task.question, "outcome": task.outcome,
        "ask_kind": getattr(task, "ask_kind", None),
        "ask_words": ASK_KINDS.get(getattr(task, "ask_kind", None) or ""),
        "lead_agent": task.lead_agent, "parent_id": task.parent_id,
        "space_id": task.space_id,
        "hire_id": task.hire_id, "session_id": task.session_id,
        "budget_tokens": task.budget_tokens, "spent_tokens": int(task.spent_tokens or 0),
        "budget_limit": B.limit_for(task, cap=budget_cap),
        "started_by": task.started_by,
        "created_at": iso(task.created_at), "updated_at": iso(task.updated_at),
        "done_at": iso(task.done_at) if task.state == "done" else None,
        # The model the person picked for the goal (`runs.goal_model`); None
        # on a goal that runs on Apollo's model.
        "model": getattr(task, "model", None), "endpoint_url": getattr(task, "endpoint_url", None),
        "label_set": task.label_set or None, "labels": _labels_of(task),
        # The project a goal that writes code works in, which the Apollo page
        # opens in the Code window (`code_project`).
        "code_project": _code_project_of(task),
        # `B2761`. Asked for in the VM: its page has the way to watch it there.
        "in_vm": vm_request.brief_asks(task.title, task.brief),
    }


def _code_project_of(task) -> Optional[Dict[str, Any]]:
    from sqlalchemy.orm import object_session
    db = object_session(task)
    if db is None:
        return None
    from src.apollo.code_project import shown
    return shown(db, task)
