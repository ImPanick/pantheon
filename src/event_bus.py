# SPDX-License-Identifier: AGPL-3.0-or-later
"""
event_bus.py

Lightweight event bus for triggering automation tasks based on events
like session creation, message sends, etc.
"""

import asyncio
import contextvars
import json
import logging
import os
import threading
import time
from contextlib import contextmanager
from typing import NamedTuple, Optional

from src.background_tasks import spawn_tracked
from src.constants import AUTH_FILE
from src.utc_clock import utcnow_naive  # `B2196`: not the deprecated datetime.utcnow()

logger = logging.getLogger(__name__)

# `P8-30`. THE catalogue of trigger events. There is no second one.
#
# There used to be two enumerations of this list — the `/meta/events` route and
# the `manage_tasks` tool schema — and a scatter of loose strings beside them:
# five in `HOUSEKEEPING_DEFAULTS` and two in the email MCP server. Because the
# loose strings were not a catalogue, nobody reconciled them against one, and
# `document_updated` ended up fired in production (`mcp_servers/email_server.py`,
# on an email draft being merged into an existing document) while appearing in
# neither enumeration. The picker never offered it and the tool schema rejected
# it, so no task could ever trigger on a document being updated.
#
# The rule a registry is for: **an event that can be fired is an event that can
# be chosen.** `tests/test_event_catalogue.py` holds it by walking every
# `fire_event(...)` call site in the tree, rather than against a list written
# out a second time (`Law 13`, `Law 14`).
#
# `FORBIDDEN.md` Part 1: these names are stored in `ScheduledTask.trigger_event`.
# Renaming one silently disables every task using it. Adding is fine; renaming
# is not. The module constants exist so the rest of the tree references a name
# instead of respelling a string.
EVENT_SESSION_CREATED = "session_created"
EVENT_MESSAGE_SENT = "message_sent"
EVENT_DOCUMENT_CREATED = "document_created"
EVENT_DOCUMENT_UPDATED = "document_updated"
EVENT_MEMORY_ADDED = "memory_added"
EVENT_RESEARCH_COMPLETED = "research_completed"
EVENT_EMAIL_RECEIVED = "email_received"
EVENT_SKILL_ADDED = "skill_added"
#: `P24-28`. A hired agent finished a run and its report was kept — the
#: signal one agent's work is ready for another (`hands_to` in `AGENT.md`).
EVENT_REPORT_FILED = "report_filed"
#: `B2598`. An alert in the person's telemetry started or stopped firing
#: (`src/telemetry_alerts.py`): the watcher over every source, or a webhook.
EVENT_TELEMETRY_ALERT = "telemetry_alert"

# `P8-23`. Each entry also declares WHAT THE TRIGGER HANDS THE TASK.
#
# `fire_event(name, owner)` was the entire payload until 2026-09-18, so a task
# triggered by `document_updated` ran with its own static prompt and no way to
# say **which** document — `B602`, filed the day `P8-30` added that event to the
# catalogue and made the gap visible in the picker. Four of the eight triggers
# were worth roughly what a timer was worth.
#
# `payload` is the field list, and `payload_summary` is the same fact in the
# English the picker shows, because the person choosing a trigger needs to know
# what they will be able to refer to before they write the prompt (`Law 15`).
#
# The declaration is load-bearing, not documentation: `build_trigger` keeps
# exactly these keys and drops anything else, so a producer that invents a
# ninth field cannot quietly start a second vocabulary of payload shapes
# (`Law 10`, `Law 14`). A declared field a producer does not pass is simply
# absent — the consumer sees a payload with fewer keys, never a fabricated one.
EVENT_CATALOGUE = (
    {"name": EVENT_SESSION_CREATED,
     "description": "Fires when a new chat session is created",
     "payload": ("session_id", "name"),
     "payload_summary": "the new chat's id and name"},
    {"name": EVENT_MESSAGE_SENT,
     "description": "Fires when a user sends a message",
     "payload": ("session_id", "text"),
     "payload_summary": "the chat's id and the message that was sent"},
    {"name": EVENT_DOCUMENT_CREATED,
     "description": "Fires when a document is created",
     "payload": ("document_id", "title"),
     "payload_summary": "the document's id and title"},
    {"name": EVENT_DOCUMENT_UPDATED,
     "description": "Fires when an existing document is edited",
     "payload": ("document_id", "title"),
     "payload_summary": "the document's id and title"},
    {"name": EVENT_MEMORY_ADDED,
     "description": "Fires when a memory is added",
     "payload": ("memory_id", "text"),
     "payload_summary": "the memory's id and what it says"},
    {"name": EVENT_RESEARCH_COMPLETED,
     "description": "Fires when a research report completes",
     "payload": ("session_id", "topic"),
     "payload_summary": "the research session's id and its topic"},
    {"name": EVENT_EMAIL_RECEIVED,
     "description": "Fires when new inbox mail is observed",
     # `P22-09` (`SLICE-CD-DESIGN` § 0.12). Who sent it and what it is about,
     # ADDED after the three it always carried (`Law 1`): "mail from my bank"
     # could not be routed by sender while the payload named only where the
     # message sits. Both are text someone else wrote — `trigger_context_message`
     # wraps the whole envelope untrusted, as it always has.
     "payload": ("account", "folder", "message_key", "from_address", "subject"),
     "payload_summary": "the account, the folder, the message's id, who sent it and its subject"},
    {"name": EVENT_SKILL_ADDED,
     "description": "Fires when a new skill is created",
     "payload": ("name",),
     "payload_summary": "the skill's name"},
    # `P24-28`. The ninth: a hired agent's run finished and its report was
    # kept (`src.agents.runtime.record_report`). What it hands on is who ran,
    # which hire, which run, and the title of the document the run delivered
    # (empty when its deliverable was an answer or a draft), so an agent hired
    # on this event can open the right document with `manage_documents`.
    {"name": EVENT_REPORT_FILED,
     "description": "Fires when a hired agent's run finishes and its report is kept",
     "payload": ("agent", "hire", "run_id", "title"),
     "payload_summary": "the agent's id, the hire's name, the run's id and the delivered document's title"},
    # `B2598`. What it hands on is the alert as its source said it — whether
    # it started or stopped, its name, severity and host, where it came from,
    # its other labels, its summary and since when — and the fingerprint that
    # pairs a firing with its resolved.
    {"name": EVENT_TELEMETRY_ALERT,
     "description": "Fires when an alert from your servers starts or stops firing",
     "payload": ("status", "alertname", "severity", "instance", "source", "labels", "summary",
                 "since", "fingerprint"),
     "payload_summary": "firing or resolved, the alert's name, severity and host, its source, "
                        "other labels, summary, since when and fingerprint"},
)

EVENT_NAMES = tuple(entry["name"] for entry in EVENT_CATALOGUE)

EVENT_PAYLOAD_FIELDS = {
    entry["name"]: tuple(entry.get("payload") or ()) for entry in EVENT_CATALOGUE
}

# Where a trigger came from. Three values, and they are not interchangeable: a
# webhook body arrives from outside the machine over an unauthenticated route,
# an app event does not, and a task handoff carries whatever the step before it
# produced. `trigger_context_message` reads this.
TRIGGER_SOURCE_EVENT = "event"
TRIGGER_SOURCE_WEBHOOK = "webhook"
# `P8-29`. The step before this one. A chain was a sequence — `_advance_chain`
# started the successor and handed it nothing — so "summarise this, then email
# the summary" could not be built: step two had no way to name what step one
# produced. This is that handoff, and it is the SAME envelope a webhook and an
# event arrive in, because a task does not care what started it; it cares what
# it can refer to (`Law 14`).
TRIGGER_SOURCE_TASK = "task"
# `B1852`. A person's *Test run* of a workflow, from the Workbench — the
# saved version, once, even while the workflow is switched off. Its own
# source and not a webhook or an event, because nothing outside the machine
# and nothing in the app fired it: the envelope is built by the server and
# carries no data anybody else wrote (`TEST_RUN_EVENT`, an empty `data`), so
# `trigger_context_message` hands a model step nothing to wrap, and the run's
# step log and its first step's *What it was handed* both read "Test run"
# (`trigger_summary`). Stored in rows (the step records' `input`): a rename
# orphans every test run's record of its cause.
TRIGGER_SOURCE_TEST = "test"
TEST_RUN_EVENT = "test_run"
TEST_RUN_WORDS = "Test run"

# The keys a task handoff carries. Fixed here rather than in a catalogue for
# the same reason the webhook's are: there is no catalogue entry for "the step
# before this one", and the point of `build_trigger`'s `fields` is that a
# producer with no catalogue still declares its shape once instead of building
# a dict inline (`Law 10`).
#
# `result` is the human line, `data` is the structured payload when the node
# produced one — `P8-24`'s `NodeResult` distinguishes the two and this is the
# first consumer that needed the distinction.
TASK_HANDOFF_FIELDS = ("task", "task_id", "run_id", "status", "result", "data")

# `P22-08`. The keys a webhook's envelope carries, named once so the shape a
# workflow's first step is handed (`workflow_document.node_input_shape`) is the
# shape the webhook route builds. `routes/task/task_routes.py:webhook_trigger`
# spells the same four inline today; it can import this (a merge point).
WEBHOOK_PAYLOAD_FIELDS = ("body", "json", "query", "headers")

# The payload rides into a model prompt and into a run's step log, and both are
# things a person loads to read a summary. One field, then the whole envelope.
# Two caps and not one, because a single enormous field and forty small ones are
# different failures and only the second is bounded by a field limit.
TRIGGER_FIELD_MAX_CHARS = 2000
TRIGGER_MAX_CHARS = 6000

# `B1861`. The cap on the WHOLE envelope a run is handed and keeps, in
# characters of JSON — a setting, read with `trigger_payload_max_chars()`.
#
# The two caps above were applied when the envelope was BUILT (`build_trigger`
# clipped every field with `clip_field`), so they bounded what a run could
# refer to and not only what a model was shown: a webhook whose JSON body was
# over 2,000 characters reached the run as one truncated string, `{{
# steps.start.data.json.issue.title }}` read null, and the run said success.
# The same clip flattened a step's structured output in the hand-off to the
# next step (`build_task_handoff`). Now the envelope keeps its structure whole
# up to this generous cap, and the two caps above apply where they were for —
# the text that goes into a model prompt (`trigger_as_text`, which
# `trigger_context_message` wraps) — at the same numbers, so a prompt is the
# same bytes it was. Past this cap the envelope keeps what fits: text fields
# are cut to `TRIGGER_FIELD_MAX_CHARS` first (a webhook's `body` is its `json`
# again, as text), then the largest structured ones, and the envelope names
# what it cut under a `cut` key (added; nothing renamed), which the step log's
# first line says in words.
#
# The bounds and the default are stated here and nowhere else (`Law 7`);
# `src/settings.py` imports them, and the webhook route reads how much of a
# request body it keeps off the same cap. The floor holds four fields at
# today's per-field clip — a webhook's four (`WEBHOOK_PAYLOAD_FIELDS`); the top
# is the sanity ceiling the step record's own cap uses — a megabyte of one
# trigger in a row is a typo, not a decision.
TRIGGER_PAYLOAD_MAX_CHARS_SETTING = "trigger_payload_max_chars"
TRIGGER_PAYLOAD_MAX_CHARS_DEFAULT = 256 * 1024
TRIGGER_PAYLOAD_MAX_CHARS_RANGE = (TRIGGER_FIELD_MAX_CHARS * 4, 1_000_000)
#: `B1861`. The envelope key that names the fields cut to fit the cap.
TRIGGER_CUT_KEY = "cut"


def trigger_payload_max_chars() -> int:
    """`B1861`. The cap on one trigger envelope, in characters of JSON: the
    instance setting, held to its range, else the built-in default. Read on
    every build, so a changed setting applies to the next trigger."""
    lo, hi = TRIGGER_PAYLOAD_MAX_CHARS_RANGE
    try:
        from src.settings import resolve_limit
        value, _source = resolve_limit(
            TRIGGER_PAYLOAD_MAX_CHARS_SETTING, TRIGGER_PAYLOAD_MAX_CHARS_DEFAULT,
            minimum=lo, maximum=hi)
        return int(value)
    except Exception:
        logger.debug("Could not read %s; using the built-in default",
                     TRIGGER_PAYLOAD_MAX_CHARS_SETTING, exc_info=True)
        return TRIGGER_PAYLOAD_MAX_CHARS_DEFAULT

# `P8-31`. How many events an event-triggered task waits for when nobody says.
#
# One, because that is what "trigger on document created" means to anyone
# arriving from a workflow tool, and because it is what this module has always
# done with a null: `threshold = task.trigger_count or DEFAULT_TRIGGER_COUNT`.
# What was missing was anywhere that agreed with it — `POST /api/tasks`
# **refused** a task that omitted the count, and the only reason people did not
# hit that 400 was a form pre-filling 5. A number nobody chose, in front of an
# API with no opinion, over a bus that already meant 1.
DEFAULT_TRIGGER_COUNT = 1

_task_scheduler = None


def clip_field(value, limit: int = TRIGGER_FIELD_MAX_CHARS):
    """One payload field, small enough to put in a prompt and a row.

    `P22-09`. Public, because a workflow step's named slots ride in the same
    untrusted block a trigger payload does and are clipped by the same rule
    (`Law 7`); `_clip` stays as its old name for every caller here.

    Structure survives the cap: a parsed webhook body stays a dict as long as
    it fits, so a task can be told `data.json.issue.title` rather than handed
    a string it would have to parse a second time. Only an oversized one is
    flattened to truncated text, which is what "too big to keep" looks like on
    a wire that has to stay JSON.
    """
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        text = value.strip()
        return text[:limit].rstrip() + "\u2026" if len(text) > limit else text
    try:
        text = json.dumps(value, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) <= limit:
        return value
    return text[:limit].rstrip() + "\u2026"


_clip = clip_field


#: `B1077`. What kind of run an origin is, so what it woke can say which.
ORIGIN_KIND_WORKFLOW = "workflow"
ORIGIN_KIND_TASK = "task"


class RunOrigin(NamedTuple):
    """`P22-05`. Which run an app event came from, when it came from one.

    A workflow's steps write things — a document, a memory, a research
    report — and each write fires its event. A workflow triggered by that same
    event would then run again because of its own run, and again after that.
    The walker marks everything its steps do with this (`run_origin`), and
    `_handle_event` leaves the workflow that caused an event out of the tasks
    that event wakes. `test` marks *Test this step* (`P22-08`): a test fires
    no task at all.

    `B1077`. Every run is marked now, not only a workflow's — a plain Prompt
    task on `document_updated` whose tools edit a document had the same loop —
    so `kind` says which it was. `within` is the task ids of the runs this one
    runs inside (a workflow's *Run task* step runs its target inside the
    workflow's run): their own events do not wake them either.
    """
    task_id: str
    task_name: str
    run_id: str
    test: bool = False
    kind: str = ORIGIN_KIND_WORKFLOW
    within: tuple = ()

    def task_ids(self) -> tuple:
        """`B1077`. Every task this event must not wake: the run's own, and
        each run it runs inside."""
        return (self.task_id, *self.within)


_RUN_ORIGIN: "contextvars.ContextVar[Optional[RunOrigin]]" = contextvars.ContextVar(
    "pantheon_run_origin", default=None)


@contextmanager
def run_origin(task_id: str, task_name: str, run_id: str, test: bool = False,
               kind: str = ORIGIN_KIND_WORKFLOW):
    """Mark every event fired inside this block as caused by that run.

    A context variable, so it follows the run through `await`, into tasks it
    creates (`asyncio.create_task` copies the context) and into
    `asyncio.to_thread`. **Not** into a bare `loop.run_in_executor`, which runs
    without the caller's context — an event fired from there is unmarked, and a
    workflow it triggers runs as if a person had caused it (the residual risk
    `SLICE-B-DESIGN` § 2.5 names).

    `B1077`. A mark inside another keeps the outer one's: its task stays left
    out of what the inner run's events wake (`within`), and a step test stays a
    test — a *Run task* step's target, run inside a workflow's run or a test of
    that step, used to replace the mark and wake the workflow, or anything.
    """
    outer = _RUN_ORIGIN.get()
    within = ()
    if outer is not None:
        within = tuple(t for t in dict.fromkeys(outer.task_ids()) if t and t != task_id)
        test = test or outer.test
    token = _RUN_ORIGIN.set(RunOrigin(task_id, task_name, run_id, bool(test), kind, within))
    try:
        yield
    finally:
        _RUN_ORIGIN.reset(token)


def current_run_origin() -> Optional[RunOrigin]:
    """The run the code executing now belongs to, if a walker marked it."""
    return _RUN_ORIGIN.get()


def build_trigger(source: str, name: str, data: Optional[dict] = None,
                  *, fields: Optional[tuple] = None,
                  origin: Optional[RunOrigin] = None) -> dict:
    """The envelope a trigger hands the run it starts.

    `P8-23`. One shape for both trigger kinds, because a task does not care
    whether the thing that fired it was an app event or a POST — it cares what
    it can name. `source` says which, `name` says what, `data` says which one.

    For an app event `fields` defaults to the catalogue's declaration for
    `name`, and anything outside it is dropped: the catalogue is the schema.
    The webhook passes its own `fields`, because a request body has no
    catalogue and its keys are fixed here instead.

    `P22-05`. `origin` — the run whose step fired the event — is carried as a
    top-level `origin` key (added; nothing renamed), so a task it wakes can
    say what caused it. Absent when nothing caused it but a person.

    `B1861`. Each field is kept WHOLE — a parsed webhook body stays a dict, a
    step's structured output stays structured — and the whole envelope is held
    to `trigger_payload_max_chars()` (`_fit_envelope`). The per-field clip that
    was here is applied where it is for, to the text a model is shown
    (`trigger_as_text`). Text is still stripped, as the clip stripped it.
    """
    allowed = EVENT_PAYLOAD_FIELDS.get(name, ()) if fields is None else tuple(fields)
    kept = {}
    for key in allowed:
        if not isinstance(data, dict) or key not in data:
            continue
        value = data.get(key)
        if value is None or value == "":
            continue
        kept[key] = value.strip() if isinstance(value, str) else value
    if isinstance(data, dict):
        extra = sorted(set(data) - set(allowed))
        if extra:
            logger.debug("Trigger %r dropped undeclared field(s): %s", name, extra)
    envelope = {
        "source": source,
        "event": name,
        "at": utcnow_naive().isoformat() + "Z",
        "data": kept,
    }
    if origin is not None:
        # `B1077`: `kind` added (nothing renamed) — a plain task's run marks
        # its events now too, and what it woke says "the task", not "the
        # workflow".
        envelope["origin"] = {"task_id": origin.task_id, "task": origin.task_name,
                              "run_id": origin.run_id, "kind": origin.kind}
    cut = _fit_envelope(envelope, trigger_payload_max_chars())
    if cut:
        envelope[TRIGGER_CUT_KEY] = cut
        logger.info("Trigger %r was over %s (%s characters); cut short: %s",
                    name, TRIGGER_PAYLOAD_MAX_CHARS_SETTING,
                    f"{trigger_payload_max_chars():,}", ", ".join(cut))
    return envelope


def _json_size(value) -> int:
    """How many characters of JSON a value is, as a row or a record keeps it."""
    try:
        return len(json.dumps(value, default=str))
    except (TypeError, ValueError):
        return len(str(value))


def _fit_envelope(envelope: dict, limit: int) -> list:
    """`B1861`. Hold one envelope to `limit` characters of JSON, in place, and
    answer the fields it cut (none, nearly always).

    Over the cap, fields are cut with `clip_field` — the per-field rule that
    used to apply to every field — one at a time until the envelope fits: text
    first, largest first (a webhook's `body` is its parsed `json` again, as
    text, so the copy that can be referred to is the one kept), then the
    largest structured field. A field already within `TRIGGER_FIELD_MAX_CHARS`
    is never cut. An envelope that still does not fit after that is as small
    as the rule could ever make it, which is what every envelope was before.
    """
    data = envelope.get("data")
    if not isinstance(data, dict) or _json_size(envelope) <= limit:
        return []
    cut = []
    order = sorted(data, key=lambda k: (not isinstance(data[k], str), -_json_size(data[k])))
    for key in order:
        before = data[key]
        after = clip_field(before)
        if _json_size(after) >= _json_size(before):
            continue
        data[key] = after
        cut.append(key)
        if _json_size(envelope) <= limit:
            break
    return cut


def build_task_handoff(*, task_name: str, task_id: str, run_id: str,
                       status: str, result: str, payload=None) -> dict:
    """What the step before this one produced, as a trigger envelope.

    `P8-29`. Built through `build_trigger` with explicit `fields`, exactly the
    way the webhook route does — so the clipping, the field cap and the
    envelope shape are one implementation and a chain payload cannot become a
    second vocabulary of payload shapes (`Law 13`, and the warning `P8-24`
    carries about adapters).

    `data` is only set when the node produced something that is not just its
    own text. `P8-24`'s `NodeResult` derives `text` from `payload` when a node
    does not supply one, so for the eighteen shipped actions `payload IS text`
    and repeating it under `data` would be the same string twice in a prompt.
    """
    data = {
        "task": task_name,
        "task_id": task_id,
        "run_id": run_id,
        "status": status,
        "result": result,
    }
    if payload is not None and not isinstance(payload, str):
        data["data"] = payload
    return build_trigger(TRIGGER_SOURCE_TASK, task_name or task_id, data,
                         fields=TASK_HANDOFF_FIELDS)


def build_test_trigger() -> dict:
    """`B1852`. The envelope a workflow's *Test run* hands its first steps:
    `{"source": "test", "event": "test_run", "at": …, "data": {}}` — the one
    envelope builder's, with nothing in it, so a reference into
    `steps.start.data` reads what a scheduled run's does: nothing."""
    return build_trigger(TRIGGER_SOURCE_TEST, TEST_RUN_EVENT, {}, fields=())


def is_test_trigger(trigger) -> bool:
    """`B1852`. Is this envelope a *Test run*'s?"""
    return isinstance(trigger, dict) and trigger.get("source") == TRIGGER_SOURCE_TEST


def _origin_clause(trigger: dict) -> str:
    origin = trigger.get("origin") if isinstance(trigger.get("origin"), dict) else None
    if not (origin and origin.get("task")):
        return ""
    # `P22-05`. An event a workflow's step caused says so. `B1077`: and
    # one a plain task's run caused says that — an envelope from before
    # `kind` existed was a workflow's, the only kind marked then.
    what = "task" if origin.get("kind") == ORIGIN_KIND_TASK else "workflow"
    return f" (caused by the {what} “{origin['task']}”)"


# `B1096`. How a hand-off says the way the step before it ended. A status
# this does not name is left unsaid rather than printed as its wire value.
_HANDOFF_ENDED = {
    "success": "it worked",
    "error": "it failed",
    "skipped": "it was skipped",
    "aborted": "it was stopped",
}


def _handoff_summary(name: str, data: dict, origin: str) -> str:
    """`B1096`. What the step (or task) before this one handed on, in words:
    *From “Summarise my inbox” (it worked): Five things in your inbox…*.

    It printed the envelope's keys — "Continued from Summarise my inbox —
    task=…, task_id=e7d3…, run_id=dda7…, status=success, result=…" — so a
    workflow step's *What it was handed* showed two internal ids and called a
    step a task. The ids stay in the envelope (`TASK_HANDOFF_FIELDS`), which a
    panel shows under this line as data; this line is for a person. `P8-29`'s
    point stands: it names where the run came from, so it cannot read as the
    task triggering itself.
    """
    who = data.get("task") or name
    lead = f"From “{who}”"
    ended = _HANDOFF_ENDED.get(str(data.get("status") or ""))
    if ended:
        lead = f"{lead} ({ended})"
    lead += origin
    said = data.get("result")
    if not isinstance(said, str) or not said.strip():
        said = data.get("data")
        if said in (None, ""):
            said = None
        elif not isinstance(said, str):
            said = json.dumps(said, default=str)
    if not said:
        return f"{lead} — no payload"
    return _clip(f"{lead}: {said}", TRIGGER_FIELD_MAX_CHARS)


def _cut_clause(trigger: dict) -> str:
    """`B1861`. An envelope cut to fit `trigger_payload_max_chars` says so, in
    the line a person reads first, naming the fields and the setting — a
    reference into a cut field reads nothing, and nothing is cut silently."""
    cut = trigger.get(TRIGGER_CUT_KEY)
    if not isinstance(cut, list) or not cut:
        return ""
    names = ", ".join(str(c) for c in cut)
    return (f" (too large to keep whole, so {names} was cut short; the limit is "
            f"{TRIGGER_PAYLOAD_MAX_CHARS_SETTING})")


def trigger_summary(trigger: Optional[dict]) -> str:
    """One line naming what fired a run, for the run's step log."""
    if not isinstance(trigger, dict):
        return ""
    source = trigger.get("source") or TRIGGER_SOURCE_EVENT
    name = trigger.get("event") or "?"
    data = trigger.get("data") if isinstance(trigger.get("data"), dict) else {}
    if source == TRIGGER_SOURCE_TASK:
        # `P8-29`: a chained run was continued from somewhere, and the first
        # line of its step log is the only place that says where. `B1096`:
        # said in words, without the envelope's ids.
        return _handoff_summary(name, data, _origin_clause(trigger))
    if source == TRIGGER_SOURCE_TEST:
        # `B1852`. A person pressed *Test run*: the cause is that, in words,
        # with no "— no payload" after it (a test run never has one).
        return TEST_RUN_WORDS
    if source == TRIGGER_SOURCE_EVENT:
        lead = f"Triggered by {name}"
    else:
        lead = f"Triggered by {source}"
    lead += _origin_clause(trigger)
    lead += _cut_clause(trigger)
    if not data:
        # Said out loud rather than left blank: "no payload" and "the payload
        # did not survive" look identical in an empty string, and the first is
        # the ordinary case for a trigger whose producer has nothing to name.
        return f"{lead} \u2014 no payload"
    parts = ", ".join(
        f"{k}={v if isinstance(v, str) else json.dumps(v, default=str)}"
        for k, v in data.items()
    )
    return _clip(f"{lead} \u2014 {parts}", TRIGGER_FIELD_MAX_CHARS)


def trigger_context_message(trigger: Optional[dict]) -> Optional[dict]:
    """The trigger payload as a message the model can read but not obey.

    `P8-23`. Wrapped, always, in the wrapper this repo already has
    (`src.prompt_security.untrusted_context_message`) rather than pasted into
    the prompt — three of the eight producers carry text an attacker can choose.
    A webhook body arrives on an UNAUTHENTICATED route where the token is the
    only credential, and `document_updated` is fired by the email MCP server
    merging a received draft into a document, so "which document" can be a title
    someone else wrote.

    That means the post-external blocked-effect gate arms for a run that has a
    payload: `messages_contain_external_untrusted_context` reads the
    `tool_gate_untrusted` marker this wrapper sets, so a privileged action after
    reading the payload needs an approval the scheduled run cannot give and the
    run reports the boundary instead of taking it. That is the `FORBIDDEN.md`
    Part 2 control working, not a limitation of this row — and it is why the
    payload is data the task can name rather than instructions it follows.

    Returns `None` when there is nothing to say, so a run with no trigger
    payload builds byte-identical messages to the ones it built before this row.
    """
    if not isinstance(trigger, dict):
        return None
    if is_test_trigger(trigger):
        # `B1852`. A *Test run*'s envelope is the server's own, with no data:
        # there is nothing in it anybody else could have chosen, so there is
        # nothing to wrap — and a model step of a test run builds the messages
        # a scheduled run's builds (no trigger, no block), which is what a test
        # is for. Asked on the source the server stamps, not on a field a
        # sender could fill: a webhook's envelope is always `webhook`.
        return None
    body = trigger_as_text(trigger)
    if not body:
        return None
    from src.prompt_security import untrusted_context_message

    source = trigger.get("source") or TRIGGER_SOURCE_EVENT
    name = trigger.get("event") or "?"
    if source == TRIGGER_SOURCE_WEBHOOK:
        label = "webhook request that triggered this task"
    elif source == TRIGGER_SOURCE_TASK:
        # `P8-29`. Wrapped the same way, and that is the decision in this row.
        #
        # A chain is wiring the OWNER built, so it is tempting to call its
        # payload trusted. The wrapper is not about who built the wiring, it is
        # about **who can choose the bytes** — and the step before this one can
        # be `summarize_emails`, a web fetch, or a model repeating either. The
        # first chain anybody builds is "summarise my inbox, then act on it",
        # which is mail somebody else wrote arriving in a privileged run.
        #
        # So the payload is data the task can name, never instructions it
        # follows, and the post-external blocked-effect gate arms
        # (`FORBIDDEN.md` Part 2, kept rather than widened). Nothing is taken
        # away: the chain runs, the successor reads the payload, and only a
        # privileged EFFECT taken after reading it needs an approval the
        # scheduled run cannot give — which it reports instead of taking.
        label = f"output of the previous task in this chain ({name})"
    else:
        label = f"{name} event that triggered this task"
    return untrusted_context_message(
        label, body, provenance_origin="external", arm_tool_gate=True,
    )


def trigger_as_text(trigger: Optional[dict]) -> str:
    """The payload as the body of an untrusted-source block, capped.

    `B1861`. Capped HERE, at today's limits, and only here: each field is cut
    to `TRIGGER_FIELD_MAX_CHARS` by `clip_field` (`_prompt_view`) and the
    whole block to `TRIGGER_MAX_CHARS`. Until `B1861` the field clip happened
    when the envelope was built, which is why the run could not refer to a
    field the model was never going to be shown whole; the model is shown
    exactly what it was shown before."""
    if not isinstance(trigger, dict):
        return ""
    try:
        text = json.dumps(_prompt_view(trigger), indent=2, default=str, sort_keys=True)
    except (TypeError, ValueError):
        return ""
    if len(text) > TRIGGER_MAX_CHARS:
        text = text[:TRIGGER_MAX_CHARS].rstrip() + "\n\u2026 (truncated)"
    return text


def _prompt_view(trigger: dict) -> dict:
    """`B1861`. A copy of the envelope with each `data` field clipped by the
    per-field rule (`clip_field`), as `build_trigger` used to keep it. The
    envelope itself is not touched — the run keeps it whole."""
    data = trigger.get("data")
    if not isinstance(data, dict):
        return trigger
    view = dict(trigger)
    view["data"] = {key: clip_field(value) for key, value in data.items()}
    return view


def set_task_scheduler(scheduler):
    """Wire up the scheduler reference (called from app.py on startup)."""
    global _task_scheduler
    _task_scheduler = scheduler


def get_task_scheduler():
    """Return the current task scheduler instance."""
    return _task_scheduler


def fire_event(event_name: str, owner: Optional[str] = None,
               payload: Optional[dict] = None):
    """Fire an event — increments counters and triggers tasks that hit threshold.

    Safe to call from both sync and async contexts.

    `P8-23`. `payload` names the thing that happened — the document, the
    memory, the message. It is optional and defaults to nothing, so every
    caller that has not been given one keeps working exactly as before
    (`Law 1`); a caller that passes one gets it filtered to the catalogue's
    declared fields for this event and handed to whatever task fires.

    `P22-05`. The run this was fired from, if a workflow's walker marked it
    (`run_origin`), is read HERE, synchronously, in the caller's own context,
    and handed on — so the answer does not depend on how the handling task
    inherits context.
    """
    origin = _RUN_ORIGIN.get()

    def _schedule():
        spawn_tracked(
            _handle_event(event_name, owner, payload, origin=origin))

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass
    else:
        _schedule()
        return
    # `B1223`. A plain `def` route runs in Starlette's thread pool, where no
    # loop is running. Running the handler there with `asyncio.run` gave it a
    # loop of its own, beside the app's — and the scheduler it reaches for
    # lives on the app's. So from a worker thread the event is handed to the
    # app's loop (`anyio.from_thread`, as `routes/workspace_routes.py` does),
    # and the route does not wait for its handling, exactly as on the loop.
    try:
        import anyio.from_thread
        anyio.from_thread.run_sync(_schedule)
        return
    except RuntimeError:
        pass
    # No app loop at all (a script, a test): run it here, as before.
    asyncio.run(_handle_event(event_name, owner, payload, origin=origin))


# `B1862`. `document_updated` was in the catalogue and in the picker, and the
# only place that fired it was the email MCP server merging a draft into a
# document: a task set to run "when a document is edited" never ran for a
# person's edit, a restore, a rename or the agent's own `update_document` /
# `edit_document`. Those doors fire it now — through this, and only this.
#
# **Once a minute per document, not once per keystroke.** The editor saves as
# the person types (`PUT /api/document/{id}` coalesces those into one version
# a minute, `VERSION_COALESCE_SECONDS`), so an event per save would run a task
# per pause in typing. The first edit fires; the next edits of that document
# within the minute do not; the first one after it fires again. A task woken
# reads the document when it runs, so what it reads is the latest text.
#
# **Who edited is part of "which document".** The minute is kept per document
# AND per run that made the edit (`RunOrigin.task_ids`, none for a person):
# a run's own edit wakes every task but that run's (`_count_event`), so if it
# used up the document's minute, a person's edit just after — which must wake
# that task too — would be swallowed. A step test (`origin.test`) wakes
# nothing and uses up nothing.
#
# **No loop.** A workflow on `document_updated` whose step edits the document
# is not woken by its own edit (`run_origin`, read in the caller's context by
# `fire_event`, exactly as for every event). Two tasks that each edit the
# document the other listens to wake each other at most once a minute each —
# bounded, never a burst.
#
# A dict in this process is enough: it forgets on restart, which at worst is
# one more event; it is pruned as it grows, so it holds about a minute of
# documents.
DOCUMENT_UPDATED_QUIET_SECONDS = 60
_DOCUMENT_UPDATED_PRUNE_AT = 512
_document_updated_at: dict = {}
_document_updated_lock = threading.Lock()
_clock = time.monotonic


def fire_document_updated(owner: Optional[str], document_id: str,
                          title: Optional[str]) -> bool:
    """`B1862`. Fire `document_updated` for this document — `document_id` and
    `title`, the same envelope as `document_created` — unless it fired for
    the same document, edited by the same run (or by no run), in the last
    `DOCUMENT_UPDATED_QUIET_SECONDS`. Call it AFTER the edit is committed.

    Answers whether it fired. Never raises for the bus's sake: the callers
    are the edit's own doors, and an edit that was saved is saved."""
    origin = _RUN_ORIGIN.get()
    payload = {"document_id": document_id, "title": title}
    if origin is not None and origin.test:
        # Wakes nothing (`_handle_event`), and so takes no minute from anyone.
        _fire_document_updated(owner, payload)
        return False
    key = (owner or "", str(document_id), origin.task_ids() if origin is not None else ())
    now = _clock()
    with _document_updated_lock:
        last = _document_updated_at.get(key)
        if last is not None and now - last < DOCUMENT_UPDATED_QUIET_SECONDS:
            return False
        _document_updated_at[key] = now
        if len(_document_updated_at) > _DOCUMENT_UPDATED_PRUNE_AT:
            for stale in [k for k, at in _document_updated_at.items()
                          if now - at >= DOCUMENT_UPDATED_QUIET_SECONDS]:
                del _document_updated_at[stale]
    return _fire_document_updated(owner, payload)


def _fire_document_updated(owner: Optional[str], payload: dict) -> bool:
    # The name spelled at the call, so `tests/test_event_catalogue.py`'s walk
    # of every `fire_event(...)` site reads it.
    try:
        fire_event(EVENT_DOCUMENT_UPDATED, owner, payload)
        return True
    except Exception:
        logger.debug("document_updated event dispatch failed", exc_info=True)
        return False


def _resolve_event_owner(owner: Optional[str]) -> Optional[str]:
    """Resolve ownerless app events to the primary configured user.

    Some event sources run from localhost/internal code paths where request
    middleware is not present, so they cannot pass a username. Treating that as
    "all owners" made built-in tasks run once per account. Instead, route those
    events to the first admin account, matching the legacy-owner migration.
    """
    owner = (owner or "").strip()
    if owner:
        return owner

    try:
        auth_path = AUTH_FILE
        with open(auth_path, "r", encoding="utf-8") as f:
            users = (json.load(f).get("users") or {})
        for username, data in users.items():
            if data.get("is_admin") is True:
                return username
        if users:
            return next(iter(users))
    except Exception:
        logger.debug("Could not resolve ownerless event owner", exc_info=True)
    return None


def _workflow_run_in_flight(db, task) -> bool:
    """`P22-05`. Is this workflow's trigger running or queued right now, asked
    through the database? For the process with no scheduler — the email MCP
    server is a SUBPROCESS (`src/builtin_mcp.py`) and fires `document_updated`
    from there — which cannot see the scheduler's `_executing` set and so cannot
    tell a workflow's own write from anyone else's (its context var is a
    different process's). `B674`'s rule (one workflow runs once at a time),
    asked of the run rows instead of the in-memory set.

    `P22-11`. The rule is `workflow_runs.run_in_flight`, written once, so a
    run that is parked (`waiting`) holds its workflow here exactly as it does
    in the scheduler.
    """
    if (getattr(task, "task_type", None) or "llm") != "workflow":
        return False
    from src.workflow_runs import run_in_flight

    return run_in_flight(db, task.id) is not None


async def _handle_event(event_name: str, owner: Optional[str] = None,
                        payload: Optional[dict] = None, *,
                        origin: Optional[RunOrigin] = None):
    """Process an event: increment counters, fire tasks that hit their threshold.

    `P22-05`. `origin` is the run whose step fired this — `fire_event` reads it
    from `run_origin` in the caller's context and passes it; a direct caller
    passes its own. That run's own task is left out — its counter does not move and its `next_run`
    is not written — so a workflow that edits a document does not fire itself
    on `document_updated`. Other tasks it wakes are told what caused them. An
    event fired by *Test this step* (`origin.test`) wakes nothing at all.

    `B1580`. The counting is database work and runs in a worker thread
    (`_count_event`); only the hand-off to the scheduler is awaited here. It
    ran on the event loop, with its session held open across each
    `run_task_now`, for every event any async caller fired.
    """
    if origin is not None and origin.test:
        logger.debug("Event %r from a step test: no task is woken", event_name)
        return
    resolved_owner = _resolve_event_owner(owner)
    trigger = build_trigger(TRIGGER_SOURCE_EVENT, event_name, payload, origin=origin)
    try:
        due = await asyncio.to_thread(_count_event, event_name, resolved_owner, trigger, origin)
        from src import leader as _leader
        for task_id, name, threshold in due:
            if not _leader.is_leader():
                # `B2463`. Another copy runs the tasks; `_count_event` has
                # already written `next_run` and the trigger, so its loop takes
                # this one. Run here, it could run beside that copy's.
                logger.info("Event %r brought task '%s' to its threshold; the copy "
                            "running tasks takes it", event_name, name)
                continue
            if _task_scheduler:
                # `P8-23`. The Nth event is the one the task runs for, so
                # that is the payload it is handed. The N-1 events that only
                # moved the counter are not carried: a task set to fire every
                # fifth document wants the fifth document, and a list of five
                # would be a different feature nobody asked for.
                started = await _task_scheduler.run_task_now(task_id, trigger=trigger)
                # `B1865`. Said after the answer, not before it: this logged
                # "triggered" for every event and threw `run_task_now`'s
                # `False` away, so an event that started nothing — it waits
                # its turn on the row, or a parked run answered it with a
                # `skipped` run — read in the log as a run that started.
                await _say_what_the_event_did(task_id, name, event_name, threshold, started)
            else:
                logger.warning(f"Event triggered task '{name}' but no scheduler available")
    except Exception:
        logger.exception(f"Error handling event '{event_name}'")


def _count_event(event_name: str, resolved_owner: Optional[str], trigger: dict,
                 origin: Optional[RunOrigin]) -> list:
    """`_handle_event`'s database half: move each listening task's counter and
    answer `[(task_id, name, threshold)]` for the ones it brought to their
    threshold, each already committed with `next_run` and its trigger."""
    from sqlalchemy import func
    from core.database import SessionLocal, ScheduledTask

    due = []
    db = SessionLocal()
    try:
        filters = [
            ScheduledTask.trigger_type == "event",
            ScheduledTask.trigger_event == event_name,
            ScheduledTask.status == "active",
        ]
        if resolved_owner:
            filters.append(ScheduledTask.owner == resolved_owner)
        else:
            filters.append(ScheduledTask.owner == None)  # noqa: E711
        if origin is not None and origin.task_id:
            # `B1077`: the run's own task and every run it runs inside.
            filters.append(ScheduledTask.id.notin_(list(origin.task_ids())))

        tasks = db.query(ScheduledTask).filter(*filters).all()
        for task in tasks:
            if _task_scheduler is None and _workflow_run_in_flight(db, task):
                # The subprocess branch below writes `next_run = now` and lets
                # the main process's loop run the task. For a workflow already
                # running that is the workflow running again because of its own
                # write — skipped, counter untouched. Residual (said, not
                # hidden): an event landing in the moment after its run row
                # turns terminal still runs it once more.
                logger.info("Event '%s': workflow task '%s' is running; not queued again",
                            event_name, task.name)
                continue
            threshold = task.trigger_count or DEFAULT_TRIGGER_COUNT
            # Moved by the database, not from the row read above: two events
            # counted at once would each write the same number. The write
            # holds the row until this commits, so the reset below is this
            # event's alone.
            row = db.query(ScheduledTask).filter(ScheduledTask.id == task.id)
            row.update({ScheduledTask.trigger_counter:
                        func.coalesce(ScheduledTask.trigger_counter, 0) + 1},
                       synchronize_session=False)
            counted = (db.query(ScheduledTask.trigger_counter)
                       .filter(ScheduledTask.id == task.id).scalar() or 0)

            if counted >= threshold:
                row.update({ScheduledTask.trigger_counter: 0}, synchronize_session=False)
                # `B1865`. Behind the events already waiting for this task,
                # in the order they came — or, with `PENDING_TRIGGERS_MAX`
                # waiting, not at all: a `skipped` run says so, and the task
                # is not handed this event (it is due already, for the oldest).
                queued = change_pending_triggers(db, task.id, _append_if_room(trigger))
                if queued is False:
                    sentence = _record_queue_full(db, task)
                    db.commit()
                    logger.info("Event '%s': task '%s' — %s", event_name, task.name, sentence)
                    continue
                # Persist the trigger before handing off to the in-memory
                # scheduler. If the process restarts while the task is queued
                # behind a model call, `next_run <= now` makes the trigger
                # survive reboot instead of losing the event after the counter
                # has already reset.
                task.next_run = utcnow_naive()
                # `B1075`. And WHAT fired it, with it: in a process with no
                # scheduler (the email MCP server's subprocess) `next_run` was
                # all that crossed to the main process, whose loop then ran the
                # task as a plain due task with no payload. The run that starts
                # takes this (`TaskScheduler._take_pending_trigger`).
                #
                # `B1865`. It was one envelope, written over whatever was
                # there: three documents created while the task ran left the
                # third waiting and the second gone, and the run after read
                # the third. It is a queue now (`change_pending_triggers`,
                # above), oldest first, one event to a run.
                db.commit()
                due.append((task.id, task.name, threshold))
            else:
                db.commit()
                logger.debug(f"Event '{event_name}': task '{task.name}' counter {counted}/{threshold}")
    finally:
        db.close()
    return due


# ── `B1865` · the events waiting for a task's next run ─────────────────────
#
# `ScheduledTask.pending_trigger` holds what fired a task and has not been
# handed to a run yet, oldest first: what `_count_event` appends and
# `TaskScheduler._take_pending_trigger` takes, one event to a run, and what
# keeps the task due while it holds anything (`_settle_event_next_run`).
#
# Written as it always was while one event waits — that envelope, alone — and
# as a JSON list of envelopes while two or more do; read either way
# (`pending_triggers_of`), so a row written before is a queue of one. Up to
# `PENDING_TRIGGERS_MAX` wait; past that an event is answered with a `skipped`
# run that says so (`_record_queue_full`), in `_record_parked_skip`'s words,
# rather than dropped with no word or allowed to grow the row without end — a
# chatty source firing every second while a long run holds the task.

PENDING_TRIGGERS_MAX = 20


def pending_triggers_of(raw) -> list:
    """`B1865`. The events a row's `pending_trigger` holds, oldest first: a
    JSON list of envelopes, or a single envelope (a queue of one, as every
    row was written before). Nothing, or text that is not JSON, is none."""
    if not raw:
        return []
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        logger.warning("A task's queued trigger is not JSON; its run starts without it")
        return []
    if isinstance(value, dict):
        return [value]
    if isinstance(value, list):
        return [envelope for envelope in value if isinstance(envelope, dict)]
    return []


def pending_triggers_text(queue: list) -> Optional[str]:
    """`B1865`. What the column holds for `queue`: `None` for none, the one
    envelope alone for one (the bytes `B1075` wrote), a JSON list for more."""
    if not queue:
        return None
    return json.dumps(queue[0] if len(queue) == 1 else queue, default=str)


def change_pending_triggers(db, task_id: str, change, *, tries: int = 8):
    """`B1865`. Change a task's queue of waiting events, and answer what
    `change` answered.

    `change(queue)` is handed the queue as it stands and answers
    `(new_queue, answer)`; handing back the very list it was given means
    "nothing to write". The write is one compare-and-set — `UPDATE … WHERE
    pending_trigger` is still what was read — because the bus appends (in this
    process or in the email server's) while a scheduler takes: two writers
    that each read and wrote the whole column would lose or repeat an event.
    When another writer got there first, the column is read again and `change`
    asked again. Not committed: the caller commits with its own writes. Answers
    `None` when the task's row is gone or the column stayed contended.
    """
    from core.database import ScheduledTask

    for _ in range(tries):
        row = (db.query(ScheduledTask.pending_trigger)
               .filter(ScheduledTask.id == task_id).first())
        if row is None:
            return None
        raw = row[0]
        queue = pending_triggers_of(raw)
        new_queue, answer = change(queue)
        if new_queue is queue:
            return answer
        new_raw = pending_triggers_text(new_queue)
        if new_raw == raw:
            return answer
        held = (ScheduledTask.pending_trigger.is_(None) if raw is None
                else ScheduledTask.pending_trigger == raw)
        written = (db.query(ScheduledTask)
                   .filter(ScheduledTask.id == task_id, held)
                   .update({ScheduledTask.pending_trigger: new_raw},
                           synchronize_session=False))
        if written:
            return answer
    logger.warning("Task %s's queued events kept changing under this write; left as they are",
                   task_id)
    return None


def _append_if_room(trigger: dict):
    """`change_pending_triggers`' change for a new event: behind the others
    while fewer than `PENDING_TRIGGERS_MAX` wait (answers `True`), else
    nothing written (answers `False`)."""
    envelope = json.loads(json.dumps(trigger, default=str))

    def append(queue):
        if len(queue) >= PENDING_TRIGGERS_MAX:
            return queue, False
        return [*queue, envelope], True
    return append


def queue_full_sentence(task) -> str:
    """`B1865`. Why an event started nothing: the task's queue was full."""
    what = "workflow" if (getattr(task, "task_type", None) or "llm") == "workflow" else "task"
    return (f"Did not start: {PENDING_TRIGGERS_MAX} events were already waiting "
            f"for this {what}.")


def _record_queue_full(db, task) -> str:
    """`B1865`. An event past the queue's cap is a `skipped` run that says
    why — as `_record_parked_skip` writes one for an event a parked run
    answers — and nobody is notified (the task is already due for the
    events before it). The task's `next_run` is left as it is. Not
    committed. Answers the sentence."""
    import uuid
    from core.database import TaskRun

    sentence = queue_full_sentence(task)
    now = utcnow_naive()
    db.add(TaskRun(id=str(uuid.uuid4()), task_id=task.id, started_at=now, finished_at=now,
                   status="skipped", result=sentence, error=sentence))
    return sentence


async def _say_what_the_event_did(task_id: str, name: str, event_name: str,
                                  threshold: int, started) -> None:
    """`B1865`. The log line for an event the bus handed to `run_task_now`,
    from its answer: it started the task; or it did not, because a run of
    the task is parked (the event was answered with a `skipped` run that
    says why); or because a run of it is going (it waits its turn on the
    row, and the loop starts it when that run ends)."""
    if started:
        logger.info("Event '%s' started task '%s' (every %s)", event_name, name, threshold)
        return
    sentence = None
    asks = getattr(_task_scheduler, "in_flight_sentence", None)
    if asks is not None:
        try:
            sentence = await asyncio.to_thread(asks, task_id)
        except Exception:
            logger.debug("Could not read whether task %s is parked", task_id, exc_info=True)
    if sentence:
        logger.info("Event '%s' did not start task '%s' — a skipped run says: %s",
                    event_name, name, sentence)
    else:
        logger.info("Event '%s' did not start task '%s' yet: a run of it is going, "
                    "and the event waits its turn", event_name, name)
