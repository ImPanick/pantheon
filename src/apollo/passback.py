# SPDX-License-Identifier: AGPL-3.0-or-later
"""A message typed to an agent that was meant for Apollo goes to Apollo.

The owner, 2026-12-26: *"if the user talks to an agent but is clearly meaning
to talk to apollo, the agent should pass that chat back to apollo..."*

Every place a person types to an agent asks `look` first (a turn of a summoned
agent, a word to a run that is working, an answer to a lead's question, an
outside agent in the Code window). It says who the message is for:

  agent    the usual case. Nothing changes and nothing is said.
  apollo   the agent does not take it. Apollo gets it, in the person's own
           words, in its own chat, and answers there.
  both     Apollo gets it, the agent carries on, and each is told to leave the
           other's part alone.
  unsure   the agent keeps it, and a line under it offers to pass it on.

How it is told, and what never decides it:

  * **Only the person's own words are read**, with the agent's name and job.
    What the agent read or wrote (a file, a page, a tool's output, its own
    replies) is not among them, so nothing it read can send a message away.
  * `may_be_for_apollo` is a cheap reading that costs no model. It is wide on
    purpose: it only says whether to ask. Most messages end here.
  * The agent's own model then answers in one word, twice, asked two ways. Two
    answers that agree are clear, unless a third look finds that the message
    only mentions Apollo, or (naming neither Apollo nor anything Apollo runs)
    is a loose remark. Anything else is *unsure*, and an
    unsure message stays where the person put it. No answer in time is unsure.

Passing a message on gives nobody anything new. It is a turn in the person's
own Apollo chat through the chat's own door (`start_turn`), so Apollo's
approvals, budgets, spaces and model rules hold as they do for words typed
there. It goes to the Apollo of the space the agent works in, so nothing
leaves an airgapped space; a labeled chat's message goes only to a chat that
holds its labels; a Nobody chat, a guest and an API token never pass anything
on. It cannot go round in a circle: only words a person typed to an agent are
looked at, never what Apollo tells one (`tool._tell`, `fleet`), and words the
person took back stay with the agent.
"""

from __future__ import annotations

import asyncio
import contextvars
import json
import logging
import re
import uuid
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Dict, Iterator, List, Optional
from urllib.parse import urlencode

from src.apollo import APOLLO_NAME
from src.apollo.errors import ApolloRefused

logger = logging.getLogger(__name__)

AGENT, FOR_APOLLO, BOTH, UNSURE = "agent", "apollo", "both", "unsure"
NOTE_TYPE = "apollo_passback"
#: offered: the agent kept it, and asks. waiting: Apollo is busy and takes it
#: next. with_apollo: it is there. taken_back: the person took it back.
#: not_sent: it could not go, and `why` says why.
STATES = ("offered", "waiting", "with_apollo", "taken_back", "not_sent")

#: The looks together. A local server busy with the agent's own run
#: answers late; the message then stays where it is.
LOOK_SECONDS = 20.0
STEER_LOOK_SECONDS = 8.0
#: Room for a model that thinks although it was asked not to.
LOOK_MAX_TOKENS = 400
#: Of a long message, what the look reads: its start and its end.
LOOK_CHARS = 3000
#: What Apollo is told of the conversation: the person's own last messages.
EXCERPT_MESSAGES = 5
EXCERPT_CHARS = 1500
#: How long a message waits for Apollo to finish what it is saying.
WAIT_SECONDS = 1800.0
WAIT_STEP = 1.0


# ── who the person is talking to ────────────────────────────────────────────

@dataclass
class Talk:
    """The agent a chat belongs to."""
    agent_id: str
    name: str
    job: str = ""
    work: str = ""
    task_id: Optional[str] = None
    space_id: Optional[str] = None


def _short(value: Any, limit: int) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def talk_of(db, owner: str, session_id: Optional[str], *, agent_id: str = "", name: str = "",
            job: str = "") -> Optional[Talk]:
    """The agent the person talks to in `session_id`: the one named (summoned
    there, or the Code window's own), else the lead or the hired agent whose
    runs write into that chat. None when the chat is no agent's."""
    from core.database import AgentHire, ApolloTask, ScheduledTask
    from src.agents import hires as H
    from src.apollo.runs import apollo_task_for_hire
    task = hire = None
    if session_id:
        task = (db.query(ApolloTask)
                .filter(ApolloTask.owner == owner, ApolloTask.session_id == str(session_id)).first())
        if task is None:
            row = (db.query(ScheduledTask.id)
                   .filter(ScheduledTask.owner == owner, ScheduledTask.session_id == str(session_id)).first())
            hire = H.hire_for_task(db, row[0]) if row is not None else None
            task = apollo_task_for_hire(db, hire.id) if hire is not None else None
            if task is not None and task.owner != owner:
                task = None
    if not (agent_id or name or task is not None or hire is not None):
        return None
    if task is not None and not agent_id:
        agent_id = task.lead_agent or ""
    if hire is not None and not agent_id:
        agent_id = hire.agent_id or ""
    if agent_id and not (name and job):
        try:
            from src.agents.catalogue import get_agent
            manifest = get_agent(owner, agent_id)
        except Exception:
            manifest = None
        name = name or getattr(manifest, "name", "") or getattr(hire, "name", "") or ""
        job = job or getattr(manifest, "tagline", "") or ""
    held = bool(task is not None and task.label_set)
    return Talk(agent_id=agent_id, name=name or ("the lead" if task is not None else "this agent"),
                job=job, work="" if task is None or held else _short(task.title, 160),
                task_id=task.id if task is not None else None,
                space_id=(task.space_id or None) if task is not None else None)


# ── the reading that costs nothing ──────────────────────────────────────────

#: Read on `_plain` words, so no part of it can run away on a strange message.
_ABOUT_APOLLO = re.compile(r"""(?imx)
  \b(?:wrong|other|another)\s(?:chat|window|thread|tab|box|place)\b
| \bmeant\s(?:for|to)\b | \bnot\s(?:meant\s)?for\syou\b | \bpass\s(?:it|this|that)\s(?:on|back|along)\b
# who does the work
| \b(?:agents?|leads?|teammates?|colleagues?|workers?|helpers?|team|crew|fleet|staff|everybody|everyone|anybody|anyone|somebody|someone|whoever)\b
| \bwho(?:'s|\sis|\selse)?\s(?:\w{1,40}ing|on)\b
| \b(?:delegat|assign|reassign|coordinat|orchestrat|supervis|hir(?:e|ing)\b|summon|spawn|spin\sup|task\sout|farm\sout|split|divvy|hand\s\S{1,60}(?:\s\S{1,60})?\s(?:to|over|off)|put\s\S{1,60}\son\b)
# the work as a whole
| \b(?:goals?|projects?|priorit\w{0,40}|reprioriti\w{0,40}|order\sof|on\shold|hold\soff|paus\w{0,40}|resum\w{0,40}|cancel\w{0,40}|drop|stop|halt|postpone\w{0,40})\b
| \b(?:everything|overall|across|as\sa\swhole|all\s(?:of\s)?(?:my|our)|comes?\sfirst|other\s(?:one|ones|things?|tasks?|work|stuff))\b
| \bwhere\s(?:are|do)\swe\b | \bhow\s(?:are|is)\s(?:things|it\sall|we)\b | \bwhat\selse\b
| \bwhat(?:'s|\sis|\sare)?\s(?:still\s)?(?:next|open|left|new|going\son|on\s(?:my|the|your)\s(?:plate|list))\b
| \b(?:status|progress|rundown|overview|waiting|stuck|pending|approv\w{0,40})\b
| \b(?:new|separate(?:ly)?|another|different|second|own)\s(?:goal|task|project|job|space|thing|plan)\b
# a turn to something else
| (?:^|[.!?;,]\s|\b(?:and|please|can\s(?:you|we)|could\s(?:you|we)|let's)\s) (?:also|meanwhile|by\sthe\sway|btw|while\syou'?re\sat\sit|start|launch|begin|kick\soff|set\sup)\b
# what Apollo keeps for the person
| \b(?:remind\w{0,40}|remember|forget|from\snow\son|always|never|brief(?:ing)?s?|check[\s-]?ins?|quiet\shours|notebook|budgets?|spaces?|boards?|schedul\w{0,40}|every\s(?:day|week|month|morning|evening|monday|tuesday|wednesday|thursday|friday|saturday|sunday))\b
""")
#: What is Apollo's to run, by its own name. A message that names one of these,
#: or Apollo, says what it is about.
_APOLLOS_OWN = re.compile(r"(?i)\b(?:agents|(?:another|other|new|second|different)\sagent|every\sagent|goals?|projects|"
                          r"new\sproject|briefings?|reminders?|check-?ins|quiet\shours|wrong\s(?:chat|window|thread))\b"
                          r"|\breprioriti")
#: A few of the commonest English words. A longer message with none of them is
#: in another language, which the list above can't read.
_ENGLISH = re.compile(r"(?i)\b(?:the|and|is|are|to|of|it|in|on|for|you|this|that|a|an|my|with|not|do|be|was|please)\b")
#: A message this long costs more to answer than to look at.
LONG_WORDS = 40


#: What a page puts in a message beside the person's words: the passages they
#: reply to (`replyQuotes.js`), the project files they named
#: (`codeChatModel.js` `withReferences`), and code.
_REPLIED_TO = re.compile(r"\A(?:↪ Replying to this part of (?:your reply|my message):\n(?:>[^\n]*(?:\n|\Z))+\n*)+")
_REFERENCED = "\n\nReferenced from the open project:\n\n"


def own_words(message: Any) -> str:
    """The person's own words in a message: what it quotes, a file it carries
    and a block of code are not theirs, and never decide where it goes."""
    text = str(message or "").replace("\r\n", "\n").replace("\r", "\n")
    text = _REPLIED_TO.sub("", text).split(_REFERENCED, 1)[0]
    text = re.sub(r"(```|~~~).*?(?:\1|\Z)", " ", text, flags=re.S)
    return "\n".join(line for line in text.split("\n")
                     if not (line.lstrip().startswith(">") or line.startswith(("    ", "\t")))).strip()


def _plain(words: str) -> str:
    """One space between words, no empty lines, and no more of a word than a
    word can be: what the lists above are read on."""
    lines = (" ".join(w[:80] for w in line.split()) for line in words.split("\n"))
    return "\n".join(line for line in lines if line)


def _names(name: Any = None) -> List[str]:
    return [n for n in dict.fromkeys((APOLLO_NAME, " ".join(str(name or "").split()))) if n]


def names_apollo(words: Any, name: Any = None) -> bool:
    return any(re.search(rf"(?<!\w){re.escape(n)}(?!\w)", str(words or ""), re.I) for n in _names(name))


def speaks_to_apollo(words: Any, name: Any = None) -> bool:
    """Whether the message opens by calling Apollo ("Apollo, …", "hey Apollo: …").
    Used only when no model could be asked."""
    who = "|".join(re.escape(n) for n in _names(name))
    return bool(re.match(rf"\s*(?:(?:hey|hi|hello|ok|okay|yo)\s+)?@?(?:{who})\s*[,:;!–—-]\s*\S",
                         own_words(words), re.I))


def may_be_for_apollo(words: Any, name: Any = None) -> bool:
    """Whether the message could be for Apollo at all. Wide on purpose: a no
    is a message about the agent's own work, and costs nothing."""
    text = own_words(words)
    if not text:
        return False
    count = len(text.split())
    if count >= LONG_WORDS or names_apollo(text, name):
        return True
    text = _plain(text)
    return bool(_ABOUT_APOLLO.search(text)) or (count >= 5 and not _ENGLISH.search(text))


# ── the looks ───────────────────────────────────────────────────────────

FIRST_LOOK = """You sort one message. A person works with a team of AI agents. Apollo is their chief of staff: it runs all their goals, starts new ones, picks and directs the agents, and keeps their settings and reminders. Each agent does one job and nothing else.

The person typed a message in the chat of ONE agent. Decide who it is for.

AGENT: it is about this agent's own job, or an answer, correction, question or small talk to this agent. This is the usual case. A message that only mentions Apollo as a topic, or that quotes something, is AGENT.
APOLLO: only Apollo can do it. It speaks to Apollo, or asks to pass something on to Apollo, or says an earlier message was meant for Apollo, or it starts, stops, orders or asks about other goals or other agents, or it changes Apollo's settings, reminders, budgets or spaces.
BOTH: one part is clearly this agent's own job and another part is clearly for Apollo.
UNSURE: it could be meant for either one.

Answer with one word: AGENT, APOLLO, BOTH or UNSURE."""

SECOND_LOOK = """A person has a team of AI agents. Each agent does one job. Apollo leads the team: it knows every goal, starts and stops goals, chooses agents, and keeps the person's reminders, budgets and settings.

The person typed a message in the chat of ONE agent. You check one thing: does the message concern that agent's own work?

YES - it asks about, changes, corrects or answers something in that agent's own work, even if Apollo is mentioned.
NO - nothing in it is about that agent's own work: it is for Apollo.
PART - some of it is, and some of it is for Apollo.

Answer with one word: YES, NO or PART."""

THIRD_LOOK = """You check one message that a person typed to an AI assistant. Is it a plain request, or a loose remark?

PLAIN - it clearly asks, orders or tells one thing, and names what it is about.
LOOSE - it is a wish or a passing remark ("someone should...", "at some point"), or it points at something without naming it ("the other one", "that thing"), or it is a general "how is it going".

Answer with one word: PLAIN or LOOSE."""

#: The third look at a message that has Apollo's name in it.
NAMED_LOOK = """A person typed a message to one AI agent. Apollo is another assistant, who leads all the agents. The name Apollo is in the message. What is it doing there?

CALLS - the person wants Apollo to hear, do or answer something: they speak to Apollo, or ask to tell or ask Apollo something, or say the message is for Apollo.
MENTIONS - Apollo is only talked about: what Apollo said or did earlier, something else that is called Apollo, or a file, a log, a mail or a text with that name in it.

Answer with one word: CALLS or MENTIONS."""


def _about(talk: Talk, work: str) -> str:
    return (f"The agent: {talk.name}." + (f" Its job: {_short(talk.job, 300)}." if talk.job else "")
            + (f" {work}: {talk.work}." if talk.work else ""))


def _to_read(words: Any) -> str:
    text = own_words(words)
    if len(text) <= LOOK_CHARS:
        return text
    half = LOOK_CHARS // 2
    return f"{text[:half].rstrip()}\n[…]\n{text[-half:].lstrip()}"


# The wording of all three is what was measured (`scripts/passback_suite.py`).
# A 3B model answers a differently framed question differently: measure again
# after any change here.

def first_messages(talk: Talk, words: Any) -> List[Dict[str, str]]:
    return [{"role": "system", "content": FIRST_LOOK},
            {"role": "user", "content": f"{_about(talk, 'It is working on')}\n\nThe message:\n<<<\n{_to_read(words)}\n>>>"
                                        "\n\nWho is it for? One word."}]


def _checked(system: str, talk: Talk, words: Any, ask: str) -> List[Dict[str, str]]:
    return [{"role": "system", "content": system},
            {"role": "user", "content": f'{_about(talk, "Its work now")}\nThe message:\n"""\n{_to_read(words)}\n"""\n{ask}'}]


def second_messages(talk: Talk, words: Any) -> List[Dict[str, str]]:
    return _checked(SECOND_LOOK, talk, words, "Does it concern this agent's own work? One word:")


def third_messages(talk: Talk, words: Any) -> List[Dict[str, str]]:
    return _checked(THIRD_LOOK, talk, words, "One word:")


def named_messages(talk: Talk, words: Any) -> List[Dict[str, str]]:
    return _checked(NAMED_LOOK, talk, words, "One word:")


def _word(answer: Any, allowed) -> Optional[str]:
    """The one word a look answered with; None when it said none, or more than
    one (a model that argues with itself has not decided)."""
    from src.text_helpers import strip_think
    try:
        text = strip_think(str(answer or ""), prose=False, prompt_echo=False)
    except Exception:
        text = str(answer or "")
    found = {w.lower() for w in re.findall(r"[A-Za-z]+", text)} & set(allowed)
    return found.pop() if len(found) == 1 else None


def settle(first: Optional[str], second: Optional[str]) -> str:
    """The two looks as one answer. Sent away only when both say so."""
    if first == AGENT:
        return AGENT
    if first == FOR_APOLLO and second == "no":
        return FOR_APOLLO
    if first in (FOR_APOLLO, BOTH) and second == "part":
        return BOTH
    return UNSURE


Ask = Callable[[List[Dict[str, str]]], Awaitable[str]]


async def judge(ask: Ask, talk: Talk, words: Any, *, name: Any = None,
                seconds: float = LOOK_SECONDS) -> str:
    """Who the message is for, asked of the model behind `ask`."""
    async def _looks() -> str:
        first = _word(await ask(first_messages(talk, words)), (AGENT, FOR_APOLLO, BOTH, UNSURE))
        if first == AGENT:
            return AGENT
        verdict = settle(first, _word(await ask(second_messages(talk, words)), ("yes", "no", "part")))
        said = own_words(words)
        if verdict == FOR_APOLLO and names_apollo(said, name) and not speaks_to_apollo(words, name):
            if _word(await ask(named_messages(talk, words)), ("calls", "mentions")) != "calls":
                return UNSURE
        elif verdict == FOR_APOLLO and not (names_apollo(said, name) or _APOLLOS_OWN.search(_plain(said))):
            # Both say it is Apollo's, and it names neither Apollo nor anything
            # Apollo runs: a loose remark ("someone should look at the
            # printer") reads that way too.
            if _word(await ask(third_messages(talk, words)), ("plain", "loose")) != "plain":
                return UNSURE
        return verdict
    try:
        return await asyncio.wait_for(_looks(), seconds)
    except asyncio.CancelledError:
        raise
    except Exception as why:  # noqa: BLE001 — a look is help, never a gate
        logger.info("Who a message is for could not be asked: %s", type(why).__name__)
        # Nobody could be asked. Only a message that opens by calling Apollo
        # is plain enough to pass on unread; the rest is offered.
        return FOR_APOLLO if speaks_to_apollo(words, name) else UNSURE


def ask_with(url: str, model: str, headers: Any = None) -> Ask:
    async def ask(messages: List[Dict[str, str]]) -> str:
        from src.llm_core import llm_call_async
        return await llm_call_async(url, model, messages, temperature=0.0, max_tokens=LOOK_MAX_TOKENS,
                                    headers=headers, timeout=int(LOOK_SECONDS), max_retries=1, thinking=False)
    return ask


# ── one message, on its way ─────────────────────────────────────────────────

@dataclass
class Handed:
    """A message passed on, as Apollo's turn carries it (`arriving`)."""
    id: str
    owner: str
    agent: str
    part: str
    story: str = ""
    message_id: Optional[str] = None

    def note(self) -> Dict[str, Any]:
        return {"type": NOTE_TYPE, "id": self.id, "side": "apollo", "state": "with_apollo",
                "agent": self.agent, "part": self.part, "round": 0}


#: The doors a message can be given back through, and the one into Apollo's
#: chat, each the route's own function, set where the route is made:
#: `turn` (a turn in a chat), `steer` (a word to a run that is working),
#: `answer` (a goal's question), `card` (a board card's), `outside` (an agent
#: from outside Pantheon in the Code window).
DOORS: Dict[str, Callable[..., Awaitable[Any]]] = {}
#: The turn fields given back with a message, as the page posted them.
SWITCHES = ("mode", "allow_bash", "allow_web_search", "use_web", "use_rag", "workspace", "plan_mode",
            "reasoning_effort", "agent", "preset_id", "attachments")
#: Of those, what goes with it to Apollo: the person's own switches and files.
#: Never the agent, its project or its plan.
TO_APOLLO = ("allow_bash", "allow_web_search", "use_rag", "attachments")

_making: contextvars.ContextVar[Optional[str]] = contextvars.ContextVar("apollo_passback", default=None)


def arriving(request: Any) -> Optional[Handed]:
    """The message passed on that this turn carries. Only the server sets it
    (`request_like`), so nothing a browser or a token sends can claim it."""
    found = getattr(getattr(request, "state", None), "apollo_passback", None)
    return found if isinstance(found, Handed) else None


def stays(request: Any) -> bool:
    """Whether the person took this message back, so the agent has it."""
    return getattr(getattr(request, "state", None), "apollo_passback_stays", None) is True


def request_like(request: Any, form: Dict[str, Any], **marks: Any):
    """A turn's own request, made of the one the person sent: the same person,
    the same sign-in, another chat. Every check the chat route makes it makes
    again."""
    from starlette.requests import Request
    body = urlencode({k: str(v) for k, v in form.items() if v is not None}).encode()
    scope = dict(request.scope)
    own = (b"content-length", b"content-type", b"transfer-encoding", b"x-pantheon-run-id")
    scope.update(
        method="POST", path="/api/chat_stream", raw_path=b"/api/chat_stream", query_string=b"",
        headers=[(k, v) for k, v in scope.get("headers") or [] if k.lower() not in own]
        + [(b"content-type", b"application/x-www-form-urlencoded"),
           (b"content-length", str(len(body)).encode())],
        state={**dict(scope.get("state") or {}), **marks})
    left = [{"type": "http.request", "body": body, "more_body": False}]

    async def receive():
        return left.pop() if left else {"type": "http.disconnect"}
    return Request(scope, receive)


@contextmanager
def making(handed: Optional[Handed]) -> Iterator[None]:
    """Around Apollo's turn: a goal it starts is this message's (`goal_made`)."""
    if handed is None:
        yield
        return
    token = _making.set(handed.id)
    try:
        yield
    finally:
        _making.reset(token)


def goal_made(db, owner: str, task_id: str) -> None:
    """A goal was started: kept with the message it was started for, so taking
    the message back stops it. Called by `tasks.create`, in its transaction."""
    pid = _making.get()
    if not pid:
        return
    row = _get(db, owner, pid)
    if row is not None:
        row.goals = json.dumps(_list(row.goals) + [task_id])


# ── the record ──────────────────────────────────────────────────────────────

def _list(value: Any) -> List[str]:
    try:
        got = json.loads(value or "[]")
    except (TypeError, ValueError):
        return []
    return [str(x) for x in got] if isinstance(got, list) else []


def _dict(value: Any) -> Dict[str, Any]:
    try:
        got = json.loads(value or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def _get(db, owner: str, pid: Any):
    from core.database import ApolloPassback as P
    return db.query(P).filter(P.id == str(pid or ""), P.owner == owner).first()


def view(row) -> Dict[str, Any]:
    """What the page is told about one. Never the words: they are in the chats."""
    return {"type": NOTE_TYPE, "id": row.id, "state": row.state, "part": row.part, "agent": row.agent_name,
            "why": row.why or "", "session": row.to_session or "", "from_session": row.from_session or "",
            "goals": len(_list(row.goals))}


def views(db, owner: str, ids: List[Any]) -> List[Dict[str, Any]]:
    from core.database import ApolloPassback as P
    wanted = [str(x) for x in ids][:100]
    rows = db.query(P).filter(P.owner == owner, P.id.in_(wanted)).all()
    for r in rows:
        if r.state == "waiting" and r.updated_at < _too_old():
            r.state, r.why = "not_sent", RESTARTED      # the copy it waited in is gone
    return [view(r) for r in rows]


def _too_old():
    """Before this, nothing can still be waiting for Apollo."""
    from datetime import timedelta
    from src.utc_clock import utcnow_naive
    return utcnow_naive() - timedelta(seconds=WAIT_SECONDS + 120)


def record(db, owner: str, talk: Talk, *, state: str, part: str = "whole", from_session: Any = None,
           from_message_id: Any = None, how: Optional[Dict[str, Any]] = None, words: Any = None):
    """One message, written down before anything is done with it. `words` only
    for one that no chat holds (an outside agent's)."""
    from core.database import ApolloPassback as P, Session as DbSession
    if words and not from_message_id and from_session:
        chat = db.query(DbSession.label_set).filter(DbSession.id == str(from_session)).first()
        if chat is not None and chat[0]:
            # A labeled chat's words stay under its key, never in this table.
            raise ApolloRefused("These words are kept in no chat, and this chat is labeled.", 409)
    row = P(id=str(uuid.uuid4()), owner=owner, from_session=str(from_session) if from_session else None,
            from_message_id=str(from_message_id) if from_message_id else None,
            agent_id=talk.agent_id or None, agent_name=talk.name, task_id=talk.task_id,
            space_id=talk.space_id, part=part, state=state, how=json.dumps(how or {}),
            words=None if from_message_id else (str(words) if words else None))
    db.add(row)
    db.flush()
    return row


def _move(db, row, frm, to: str, **more: Any) -> bool:
    """`frm` to `to`, once: of two presses, or a press and the wait ending,
    one wins and the other finds it gone."""
    from core.database import ApolloPassback as P
    frm = (frm,) if isinstance(frm, str) else tuple(frm)
    done = (db.query(P).filter(P.id == row.id, P.state.in_(frm))
            .update({"state": to, **more}, synchronize_session=False))
    db.commit()
    db.refresh(row)
    return bool(done)


HELD_BY_LABELS = "This chat is labeled {names}, and your Apollo chat isn't, so it stayed here."


def aim(db, owner: str, row) -> str:
    """The Apollo chat it goes to: the one of the space the agent works in, so
    an airgapped space's words stay inside it. A labeled chat's go only to a
    chat that holds its labels. Refused in a sentence."""
    from core.database import ApolloTask, Session as DbSession
    from src.apollo import spaces as S
    from src.label_policy import parse_set
    sid = S.chat_for(db, owner, row.space_id)
    held: set = set()
    for model, key in ((DbSession, row.from_session), (ApolloTask, row.task_id)):
        got = db.query(model.label_set).filter(model.id == key).first() if key else None
        held |= set(parse_set(got[0])) if got is not None else set()
    chat = db.query(DbSession.label_set).filter(DbSession.id == sid).first()
    if held - set(parse_set(chat[0] if chat else None)):
        from src.apollo.label_scope import _names
        from src.label_policy import canonical_set
        raise ApolloRefused(HELD_BY_LABELS.format(names=_names(db, canonical_set(held))), 409)
    row.to_session = sid
    db.flush()
    return sid


# ── what Apollo is told about it ────────────────────────────────────────────

def _their_words(history: Any, owner: str, *, before: Any = None) -> List[str]:
    """The person's own last messages in the chat, oldest first. Theirs alone:
    what the agent said or read there may hold words from anywhere."""
    from src import infra as I
    from src.apollo.runs import APOLLO_TASK_PROMPT
    from src.infra_words import _typed
    out: List[str] = []
    seen = before is None
    for m in reversed(list(history or [])):
        meta = getattr(m, "metadata", None) or {}
        if not seen:
            seen = str(meta.get("_db_id") or "") == str(before)
            continue
        if getattr(m, "role", "") != "user" or meta.get("hidden"):
            continue
        author = meta.get("author_id")
        if author and I.account(str(author)) != I.account(owner):
            continue        # a guest in this chat
        content = own_words(_typed(meta, m.content))
        if content and content != APOLLO_TASK_PROMPT:
            out.append(_short(content, 400))
        if len(out) >= EXCERPT_MESSAGES:
            break
    out.reverse()
    while out and sum(len(x) for x in out) > EXCERPT_CHARS:
        out.pop(0)
    return out


def story_of(row, *, goal: Any = None, said: Optional[List[str]] = None, answered: bool = False) -> str:
    """The lines Apollo reads beside the message: whom it was said to, about
    what, and what the person said there before."""
    agent = row.agent_name
    bits = [f"They typed their newest message in {agent}'s chat, not here. It was for you, so {agent} passed it on, "
            "word for word. Take it as said to you and answer here."]
    if goal is not None:
        bits.append(f"{agent} works on the goal “{goal.title}” ({goal.state}, id {goal.id}). "
                    "“This”, “it” or “the other one” may mean that goal.")
    if row.part == "part":
        bits.append(f"{agent} is doing its own part of the message now. Do only the part that is for you, and "
                    f"leave {agent}'s part alone.")
    elif answered:
        bits.append(f"{agent} had already read it there. Don't do again what {agent} did.")
    else:
        bits.append(f"{agent} is doing nothing about it, so it is yours. Don't send it back to {agent} as it is.")
    if said:
        bits.append("What they wrote there just before, oldest first:\n" + "\n".join(f"- {x}" for x in said))
    if row.from_session:
        bits.append(f"The whole conversation there is chat {row.from_session}: read it with `read_chat` when "
                    "something it points at is missing here.")
    return "\n".join(bits)


def _tell_the_story(db, sm, row, answered: bool) -> str:
    from core.database import ApolloTask
    from src.route_locality import locality
    goal = (db.query(ApolloTask).filter(ApolloTask.id == row.task_id, ApolloTask.owner == row.owner).first()
            if row.task_id else None)
    if goal is not None:
        from src.apollo.tasks import held_back
        goal = None if held_back(goal) and goal.label_set else goal
    said: List[str] = []
    try:
        there = sm.get_session(row.from_session) if row.from_session else None
        here = sm.get_session(row.to_session)
        # What was said to a local model isn't told to a cloud one: only the
        # message itself goes, as if it had been typed there.
        if there is not None and not (locality(getattr(there, "endpoint_url", "")) == "local"
                                      and locality(getattr(here, "endpoint_url", "")) != "local"):
            said = _their_words(there.history, row.owner, before=row.from_message_id)
    except Exception:  # noqa: BLE001 — the story is help; the message goes without it
        logger.info("Passing a message on without what was said before it", exc_info=True)
    return story_of(row, goal=goal, said=said, answered=answered)


# ── passing it on ───────────────────────────────────────────────────────────

RESTARTED = "Pantheon restarted before Apollo could take it."
TOO_LONG = "Apollo was busy for too long to take it."
GONE = "The message isn't there any more."
FAILED = "Apollo could not take it just now."


def _in_db(fn: Callable[[Any], Any]) -> Any:
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        out = fn(db)
        db.commit()
        return out
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def _manager():
    from core.models import get_session_manager_instance
    return get_session_manager_instance()


def _message(session_id: Any, message_id: Any) -> Optional[str]:
    """What the person typed in one message, without what a file sent with it
    says (the file goes by its id). None when the message is gone."""
    if not (session_id and message_id):
        return None
    try:
        history = _manager().get_session(session_id).history
    except Exception:  # noqa: BLE001 — a deleted chat
        return None
    for m in reversed(list(history or [])):
        if str((getattr(m, "metadata", None) or {}).get("_db_id") or "") == str(message_id):
            from src.infra_words import _typed
            return _typed(m.metadata, m.content)
    return None


def _sentence(detail: Any) -> str:
    if isinstance(detail, dict):
        detail = detail.get("sentence") or detail.get("message")
    return str(detail) if detail else FAILED


def _busy(session_id: str) -> bool:
    from src import agent_runs
    return agent_runs.is_running(session_id) or agent_runs.is_preparing(session_id)


async def _clear(coro) -> Any:
    """Run it as itself: none of the agent's turn (its route guard, its
    labels, its effort) reaches Apollo's."""
    return await asyncio.create_task(coro, context=contextvars.Context())


async def pass_on(request: Any, owner: str, pid: str, *, frm=("offered", "not_sent"),
                  answered: bool = False) -> Dict[str, Any]:
    """Send one on: now, or when Apollo has finished what it is saying. What
    became of it, as `view`."""
    def ready(db):
        row = _get(db, owner, pid)
        if row is None:
            raise ApolloRefused("That message isn't here any more.", 404)
        if not _move(db, row, frm, "waiting", why=None):
            return view(row), False
        try:
            aim(db, owner, row)
        except ApolloRefused as no:
            _move(db, row, "waiting", "not_sent", why=no.sentence)
            return view(row), False
        db.commit()
        return view(row), True
    seen, go = await asyncio.to_thread(_in_db, ready)
    if not go:
        return seen
    if _busy(seen["session"]):
        from src.background_tasks import spawn_tracked
        spawn_tracked(_wait_then_send(request, owner, pid, seen["session"], answered))
        return seen
    return await _send(request, owner, pid, answered)


async def pass_offered(request: Any, owner: str, pid: str) -> Dict[str, Any]:
    """The person pressed *Pass it on*. The agent kept the message and may be
    answering it now: that stops, so two don't do one thing."""
    from src import agent_runs

    def of(db):
        row = _get(db, owner, pid)
        if row is None:
            raise ApolloRefused("That message isn't here any more.", 404)
        how = _dict(row.how)
        return row.from_session, how.get("run"), row.state == "offered" or bool(how.get("kept"))
    sid, run, kept = await asyncio.to_thread(_in_db, of)
    if kept and sid and run:
        agent_runs.stop(sid, run)
    return await pass_on(request, owner, pid, answered=kept)


async def _agent_has_it(owner: str, pid: str) -> None:
    """Apollo refused it at once, so the agent takes it after all."""
    def write(db):
        row = _get(db, owner, pid)
        row.how = json.dumps({**_dict(row.how), "kept": True})
    await asyncio.to_thread(_in_db, write)


async def _wait_then_send(request: Any, owner: str, pid: str, to: str, answered: bool) -> None:
    waited = 0.0
    while _busy(to) and waited < WAIT_SECONDS:
        await asyncio.sleep(WAIT_STEP)
        waited += WAIT_STEP
        if waited % 15 < WAIT_STEP and not await asyncio.to_thread(_in_db, lambda db: _still(db, owner, pid)):
            return
    if _busy(to):
        await asyncio.to_thread(_in_db, lambda db: _move(db, _get(db, owner, pid), "waiting", "not_sent",
                                                         why=TOO_LONG))
        return
    await _send(request, owner, pid, answered)


def _still(db, owner: str, pid: str) -> bool:
    row = _get(db, owner, pid)
    return row is not None and row.state == "waiting"


async def _send(request: Any, owner: str, pid: str, answered: bool) -> Dict[str, Any]:
    """Start Apollo's turn with it, through the chat's own door."""
    def load(db):
        row = _get(db, owner, pid)
        if row is None or row.state != "waiting":
            return row and view(row), None, None, None
        words = row.words or _message(row.from_session, row.from_message_id)
        if not words and not _dict(row.how).get("attachments"):
            _move(db, row, "waiting", "not_sent", why=GONE)
            return view(row), None, None, None
        if not _move(db, row, "waiting", "with_apollo"):
            return view(row), None, None, None
        how = _dict(row.how)
        return (view(row), words or "", {k: how[k] for k in TO_APOLLO if how.get(k)},
                Handed(id=row.id, owner=owner, agent=row.agent_name, part=row.part,
                       story=_tell_the_story(db, _manager(), row, answered)))
    seen, words, switches, handed = await asyncio.to_thread(_in_db, load)
    if handed is None:
        return seen or {}
    why = run_id = None
    try:
        run_id = await _clear(DOORS["turn"](request, session=seen["session"], words=words,
                                            form={"allow_bash": "false", **switches, "mode": "agent"},
                                            apollo_passback=handed))
    except Exception as no:  # noqa: BLE001 — the message stays with the agent, and it is said
        why = _sentence(getattr(no, "detail", None) or getattr(no, "sentence", None))
        logger.info("A message could not be passed on to Apollo: %s", type(no).__name__,
                    exc_info=not hasattr(no, "detail"))

    def settle_it(db):
        row = _get(db, owner, pid)
        if why is not None:
            _move(db, row, "with_apollo", "not_sent", why=why)
        else:
            row.run_id, row.to_message_id, row.words = run_id, handed.message_id, None
            db.commit()
        return view(row)
    try:
        now = await asyncio.to_thread(_in_db, settle_it)
    except Exception:  # noqa: BLE001 — Apollo has it whatever the record says
        logger.warning("What became of a message passed on was not written down", exc_info=True)
        return {**seen, **({"state": "not_sent", "why": why} if why is not None else {})}
    if now["state"] == "taken_back" and run_id:         # while it was being started
        from src import agent_runs
        agent_runs.stop(now["session"], run_id)
    return now


# ── taking it back ──────────────────────────────────────────────────────────

def _taken_line(agent: Optional[str], stopped: List[str]) -> str:
    line = (f"You took that one back: it was for {agent}. I've dropped it" if agent
            else "You stopped that one as it was passed on. I've dropped it")
    if not stopped:
        return line + "."
    names = " and ".join(f"“{t}”" for t in stopped[:3]) + (" and others" if len(stopped) > 3 else "")
    return f"{line} and stopped what I had started for it: {names}."


async def take_back(request: Any, owner: str, pid: str, *, give_back: bool = True) -> Dict[str, Any]:
    """The person says it was for the agent after all. Apollo stops, the goals
    it started for it stop, and the agent gets the words as they were typed
    (`give_back` False: nobody does, the person stopped it).
    What Apollo had already finished stays, in its own chat."""
    from src import agent_runs

    def take(db):
        row = _get(db, owner, pid)
        if row is None:
            raise ApolloRefused("That message isn't here any more.", 404)
        was = row.state
        words = row.words or _message(row.from_session, row.from_message_id) or _message(
            row.to_session, row.to_message_id)
        if was not in ("waiting", "with_apollo") or not _move(db, row, (was,), "taken_back", words=None):
            return view(row), None
        return view(row), {"was": was, "words": words, "how": _dict(row.how), "run": row.run_id,
                           "goals": _list(row.goals), "agent": row.agent_name, "task": row.task_id}
    seen, took = await asyncio.to_thread(_in_db, take)
    if took is None:
        return seen
    if took["was"] == "with_apollo":
        if took["run"]:
            agent_runs.stop(seen["session"], took["run"])
        stopped = await _stop_goals(owner, pid)
        await _say_in(seen["session"], _taken_line(took["agent"] if give_back else None, stopped))
        seen["stopped"] = stopped
    if seen["part"] == "part" or not give_back:
        seen["back"] = "kept"       # the agent has had it all along
        return seen
    if not took["words"] and not took["how"].get("attachments"):
        seen["back"], seen["why"] = "", GONE
        return seen
    door = DOORS.get(str(took["how"].get("door") or "turn"))
    try:
        seen["back"] = await _clear(_give_back(door, request, seen, took))
    except Exception as no:  # noqa: BLE001 — said, and the words are still in both chats
        seen["back"], seen["why"] = "", _sentence(getattr(no, "detail", None) or getattr(no, "sentence", None))
        logger.info("A message taken back could not be given to the agent again: %s", type(no).__name__)
    return seen


async def _give_back(door, request, seen, took) -> str:
    from src import agent_runs
    how, sid = took["how"], seen["from_session"]
    if how.get("door") in (None, "", "turn", "steer"):
        if sid and agent_runs.is_steerable(sid) and took["words"]:
            if await DOORS["steer"](request, session=sid, words=took["words"]):
                return "steered"
        await DOORS["turn"](request, session=sid, words=took["words"] or "",
                            form={"mode": "agent", **{k: how[k] for k in SWITCHES if how.get(k)}},
                            apollo_passback_stays=True)
        return "started"
    if door is None:
        raise ApolloRefused(FAILED)
    await door(request, words=took["words"], how=how)
    return "answered"


async def _stop_goals(owner: str, pid: str) -> List[str]:
    """Stop the goals Apollo started for the message, as their Stop does."""
    from src.apollo import runs, tasks as T
    from src.apollo.tool import _stop_runs

    def stop(db):
        titles, ids = [], []
        for gid in _list(_get(db, owner, pid).goals):
            try:
                if T.get(db, owner, gid).state == "done":
                    continue
                out = runs.stopped(db, owner, gid)
            except ApolloRefused:
                continue
            titles.append(out["task"].title)
            ids += out["runs"]
        return titles, ids
    titles, ids = await asyncio.to_thread(_in_db, stop)
    await _stop_runs(ids)
    return titles


async def _say_in(session_id: str, line: str) -> None:
    """One line of Apollo's in one chat, after the run that was stopped has
    saved what it had said."""
    from core.models import ChatMessage
    from src import agent_runs
    run = agent_runs.get_active_run(session_id)
    task = getattr(run, "task", None)
    if task is not None and not task.done():
        await asyncio.wait({task}, timeout=3.0)
    try:
        await asyncio.to_thread(_manager().add_message, session_id, ChatMessage("assistant", line, metadata={}))
    except Exception:  # noqa: BLE001 — the note on the message says it too
        logger.info("Could not say in Apollo's chat that a message was taken back", exc_info=True)


def recover() -> int:
    """After a restart: what was waiting for Apollo has nobody waiting with it.
    It is marked so, with *Pass it on* to try again, and Apollo says it."""
    from core.database import ApolloPassback as P
    from src import leader

    def lost(db):
        rows = db.query(P).filter(P.state == "waiting")
        if not leader.alone():
            rows = rows.filter(P.updated_at < _too_old())   # another copy may be holding the rest
        rows = rows.all()
        out = [(r.to_session, r.agent_name) for r in rows]
        for r in rows:
            r.state, r.why = "not_sent", RESTARTED
        return out
    found = _in_db(lost)
    from core.models import ChatMessage
    for sid, agent in found:
        try:
            _manager().add_message(sid, ChatMessage("assistant", (
                f"Something you typed to {agent} was on its way to me when Pantheon restarted, so I don't have "
                f"it. It's still in {agent}'s chat, with Pass it on under it."), metadata={}))
        except Exception:  # noqa: BLE001
            logger.info("Could not say that a message was lost on the way to Apollo", exc_info=True)
    return len(found)


# ── at the door ─────────────────────────────────────────────────────────────

LEAVE_THE_REST = ("Part of the person's newest message was for {name}, their chief of staff, which has it now. "
                  "Do your own part of it. Leave the rest alone, and don't say you will do it.")


@dataclass
class Door:
    """One message typed to an agent, from before it is read to who has it."""
    owner: str
    talk: Talk
    words: str
    session: Optional[str] = None
    message_id: Optional[str] = None
    how: Dict[str, Any] = field(default_factory=dict)
    seconds: float = LOOK_SECONDS
    note: Optional[Dict[str, Any]] = None
    verdict: str = AGENT

    @property
    def gone(self) -> bool:
        """Apollo has it (or takes it next), and the agent leaves it alone."""
        return self.verdict == FOR_APOLLO and (self.note or {}).get("state") in ("waiting", "with_apollo")

    @property
    def line(self) -> Optional[str]:
        """What the agent is told when Apollo has a part of it."""
        if self.verdict == BOTH and (self.note or {}).get("state") in ("waiting", "with_apollo"):
            return LEAVE_THE_REST.format(name=APOLLO_NAME)
        return None

    def said_line(self) -> str:
        """What the agent's chat says about a message that was Apollo's."""
        note = self.note or {}
        return passed_line(note) if self.gone else NOT_PASSED.format(name=APOLLO_NAME, why=note.get("why") or FAILED)

    async def decide(self, ask: Ask, request: Any) -> None:
        """Read it, and pass it on if it is clearly Apollo's."""
        self.verdict = await judge(ask, self.talk, self.words, seconds=self.seconds)
        await self.settle(request)

    async def settle(self, request: Any) -> None:
        """Do what the verdict says. Anything that goes wrong leaves the
        message with the agent, where the person put it."""
        try:
            if self.verdict == AGENT:
                return
            offered = self.verdict == UNSURE
            if self.session and self.how.get("door") == "turn":
                from src import agent_runs
                self.how["run"] = agent_runs.get_run_id(self.session)
            pid = await asyncio.to_thread(_in_db, lambda db: record(
                db, self.owner, self.talk, state="offered", part="part" if self.verdict == BOTH else "whole",
                from_session=self.session, from_message_id=self.message_id, how=self.how,
                words=self.words).id)
            if offered:
                seen = {"id": pid, "state": "offered", "part": "whole", "why": ""}
            else:
                seen = await self._pass(request, pid)
                if seen.get("state") == "not_sent":
                    await _agent_has_it(self.owner, pid)
            self.note = {"type": NOTE_TYPE, "side": "agent", "agent": self.talk.name, "round": 0,
                         **{k: seen.get(k) for k in ("id", "state", "part", "why", "session") if seen.get(k)}}
            if self.gone:
                self.note.pop("round")      # under the agent's one line, not above an answer
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            logger.warning("A message to an agent was not looked at for Apollo", exc_info=True)
            self.verdict, self.note = AGENT, None


    async def _pass(self, request: Any, pid: str) -> Dict[str, Any]:
        """Pass it on, whole or not at all: Stop pressed in the middle (or a
        newer message) lets the step end and then takes it back."""
        from src.background_tasks import spawn_tracked
        going = spawn_tracked(pass_on(request, self.owner, pid))
        try:
            return await asyncio.shield(going)
        except asyncio.CancelledError:
            async def undo():
                await asyncio.wait({going})
                await take_back(request, self.owner, pid, give_back=False)
            spawn_tracked(undo())
            raise


def passed_line(note: Dict[str, Any]) -> str:
    """The agent's own words when it passes one on whole."""
    if note.get("state") == "waiting":
        return (f"That one is for {APOLLO_NAME}, so I've passed it on. {APOLLO_NAME} is in the middle of something "
                "and takes it next.")
    return f"That one is for {APOLLO_NAME}, so I've passed it on. The answer comes in {APOLLO_NAME}'s chat."


def at_the_door(db, owner: Optional[str], words: Any, *, session: Any = None, agent_id: str = "", name: str = "",
                job: str = "", how: Optional[Dict[str, Any]] = None, message_id: Any = None,
                seconds: float = LOOK_SECONDS, talk: Optional[Talk] = None) -> Optional[Door]:
    """The door a message goes through, or None when it plainly stays: it can't
    be for Apollo by its words, this chat is no agent's, it is Apollo's own
    chat, or the person took the same words back here before."""
    if not owner or not may_be_for_apollo(words):
        return None
    from src.apollo import spaces as S
    own, space_id = S.space_of_session(db, owner, session)
    if own and not (agent_id or name):
        return None
    talk = talk or talk_of(db, owner, session, agent_id=agent_id, name=name, job=job)
    if talk is None or _took_back(db, owner, session, words):
        return None
    if own:
        talk.space_id = space_id
    return Door(owner=owner, talk=talk, words=str(words), session=str(session) if session else None,
                message_id=str(message_id) if message_id else None, how=dict(how or {}), seconds=seconds)


def _took_back(db, owner: str, session: Any, words: Any) -> bool:
    from core.database import ApolloPassback as P
    if not session:
        return False
    rows = (db.query(P).filter(P.owner == owner, P.from_session == str(session), P.state == "taken_back")
            .order_by(P.updated_at.desc()).limit(5).all())
    same = " ".join(str(words or "").split())
    return any(" ".join((_message(r.from_session, r.from_message_id) or "").split()) == same for r in rows)


async def typed(request: Any, owner: Optional[str], words: Any, *, session: Any = None, task_id: Any = None,
                talk: Optional[Talk] = None, how: Optional[Dict[str, Any]] = None, agent_id: str = "",
                name: str = "", job: str = "", seconds: float = STEER_LOOK_SECONDS,
                split: bool = True) -> Optional[Door]:
    """Words typed to an agent anywhere but in a turn of its chat: a word to a
    run that is working, an answer to a goal's question, a message to an agent
    from outside Pantheon. Settled when this returns; None when they plainly
    stay. Passed on whole, they and the agent's line are kept in its chat.
    `split` False: these words can't be given to the agent with a line beside
    them, so a message for both stays whole, with the offer."""
    from fastapi import HTTPException
    from src.auth_helpers import request_is_a_person
    from src.tool_privileges import refuse_unless
    if not owner or stays(request) or "look" not in DOORS or not may_be_for_apollo(words):
        return None
    try:
        if not request_is_a_person(request):
            return None         # a token, or an agent through its own loopback
        refuse_unless(request, "can_use_assistant")
    except HTTPException:
        return None

    def at(db):
        chat = session or (_chat_of(db, owner, task_id) if task_id else None)
        who = name or ("the lead" if chat is None and task_id else "")
        door = at_the_door(db, owner, words, session=chat, talk=talk, agent_id=agent_id, name=who, job=job,
                           how=how, seconds=seconds)
        if door is None:
            return None, None
        if chat is None and task_id:
            _of_goal(db, owner, door.talk, task_id)
        return door, chat or _apollo_chat(db, owner, door.talk.space_id)
    try:
        door, asked_as = await asyncio.to_thread(_in_db, at)
        if door is None or not asked_as:
            return None
        ask = await DOORS["look"](request, owner=owner, session=asked_as)
        if ask is None:
            return None
        door.verdict = await judge(ask, door.talk, door.words, seconds=door.seconds)
        if door.verdict == AGENT:
            return None
        if door.verdict == BOTH and not split:
            door.verdict = UNSURE
        from core.models import ChatMessage
        if door.verdict == FOR_APOLLO and door.session:
            said = ChatMessage("user", door.words, metadata={})
            await asyncio.to_thread(_manager().add_message, door.session, said)
            door.message_id = str((said.metadata or {}).get("_db_id") or "") or None
        await door.settle(request)
        if door.verdict == FOR_APOLLO and door.session:
            await asyncio.to_thread(_manager().add_message, door.session, ChatMessage(
                "assistant", door.said_line(), metadata={"agent_notes": [door.note]} if door.note else {}))
        return door
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 — help, never a gate: the agent has it
        logger.warning("Words to an agent were not looked at for Apollo", exc_info=True)
        return None


NOT_PASSED = "That one read like it was for {name}, but it stays with me: {why}"


def _chat_of(db, owner: str, task_id: Any) -> Optional[str]:
    from src.apollo.chat import task_chat
    try:
        return task_chat(db, owner, task_id)["session_id"]
    except ApolloRefused:
        return None


def _apollo_chat(db, owner: str, space_id: Optional[str]) -> Optional[str]:
    from src.apollo import spaces as S
    try:
        return S.chat_for(db, owner, space_id)
    except ApolloRefused:
        return None


def _of_goal(db, owner: str, talk: Talk, task_id: Any) -> None:
    from src.apollo import tasks as T
    goal = T.get(db, owner, task_id)
    talk.task_id, talk.space_id = goal.id, goal.space_id or None
    talk.work = "" if goal.label_set else _short(goal.title, 160)


def handed(door: Optional[Door]) -> Optional[Dict[str, Any]]:
    """What a route answers with about words that were looked at: the note the
    page draws, and the agent's line when Apollo has them."""
    if door is None or not door.note:
        return None
    whole = door.verdict == FOR_APOLLO
    return {**door.note, "gone": door.gone, **({"line": door.said_line()} if whole else {})}


def for_agent(door: Optional[Door], words: str) -> str:
    """The words as the agent gets them: with a line beside them when a part
    is Apollo's."""
    return f"{words}\n\n({door.line})" if door is not None and door.line else words
