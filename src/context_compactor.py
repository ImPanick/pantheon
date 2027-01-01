# SPDX-License-Identifier: AGPL-3.0-or-later
"""
context_compactor.py

Auto-compacts conversation history when approaching context window limits.
Summarizes older messages via the same LLM, preserving key context.
"""

import json
import asyncio
import logging
import re
from typing import Any, Dict, List, Optional

from src.model_context import get_context_length, estimate_tokens, estimate_text_tokens
from src.llm_core import llm_call_async
from src.endpoint_resolver import resolve_endpoint
from core.models import ChatMessage

logger = logging.getLogger(__name__)


def _content_as_text(content: Any) -> str:
    """Flatten a message's content to plain text.

    Handles the three shapes that flow through history: a plain string, a
    multimodal list of content blocks (vision/image attachments), and None
    (assistant turns that carried only native tool_calls persist content as
    None). Returns "" for anything without text so callers can safely slice
    the result.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return " ".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("text")
        )
    return ""


COMPACT_THRESHOLD = 0.85  # Trigger compaction at 85% of context window
SUMMARY_MAX_TOKENS = 1024
SMALL_CONTEXT_LIMIT = 8192  # Models with context <= this get aggressive trimming

#: `B2134`. What a compaction leaves word for word before the person's latest
#: message, as a share of the room it measured against: the rest of what came
#: before is the summary. It was the newer half by count.
COMPACT_TAIL_SHARE = 0.05
#: …and never more than this many tokens, however large the room: on a 200K
#: window 5% would keep 10K of old turns word for word.
COMPACT_TAIL_CAP = 1000
#: `B2134`. A summary is asked to be this share of what it replaces, between
#: `SUMMARY_MIN_TOKENS` and `SUMMARY_MAX_TOKENS`.
SUMMARY_OF_REPLACED = 0.05

# `B2134`. A state record for the model that carries on, not a report for a
# person. The owner, 2026-11-15: *"condense to a machine-readable super-fast
# summary... Reducing 200k down to ~sub 1k is the goal"*. One fact a line,
# keyed, values copied exactly; the markdown report it replaced spent its
# tokens on headings and prose.
SELF_SUMMARY_SYSTEM_PROMPT = """You compact a conversation into a state record so the work can continue in a fresh context. The reader is a model, not a person. Everything you leave out is lost: keep every fact that matters and drop only wording.

First line, exactly: SUMMARY turns={count} compactions={n}

Then only lines of the form KEY: value, in this order. GOAL and STATE appear once; the others repeat, one item a line:
GOAL: what the user wants
RULE: a constraint, preference or limit the user set
FACT: a name, path, command, URL, number, version, id or setting, copied exactly
DECIDED: a decision and its reason
DONE: an action taken and its result
FILE: path = what changed in it or why it matters
ERROR: an error met = how it was resolved
STATE: where things stand at the end
OPEN: what remains, a question or a blocker

Rules:
- If the transcript begins with an EARLIER SUMMARY, merge it: keep every line of it that still holds.
- No headings, no prose, no greetings, no commentary about summarizing.
- Abbreviate words freely; never abbreviate or round a value.
- Stay under {budget} tokens."""


def normalize_compaction_summary(summary: str) -> str:
    """Remove redundant leading title text before adding our wrapper."""
    text = (summary or "").strip()
    text = re.sub(r"^(?:#{1,3}\s*)?Conversation Summary\s*", "", text, flags=re.IGNORECASE)
    text = re.sub(r"^\*\*Conversation Summary\*\*\s*", "", text, flags=re.IGNORECASE)
    return text.lstrip()


def _sanitize_tool_messages(msgs: List[Dict]) -> List[Dict]:
    """Drop orphaned `tool` messages and dangling assistant `tool_calls`.

    OpenAI's API requires every `role:"tool"` message to immediately
    follow an assistant message that carries `tool_calls` (or another
    tool message in the same batch). Front-trimming the history can cut
    the assistant `tool_calls` parent while keeping its tool responses,
    which triggers: "messages with role 'tool' must be a response to a
    preceding message with 'tool_calls'". This pass repairs that:
      - drops `tool` messages with no valid preceding tool_calls
      - drops assistant `tool_calls` messages whose tool responses were
        all trimmed away (some providers reject unanswered tool_calls)
    """
    # Pass 1: drop orphan tool messages.
    cleaned: List[Dict] = []
    in_batch = False  # are we right after an assistant tool_calls (or mid-batch)?
    for m in msgs:
        role = m.get("role")
        if role == "tool":
            if in_batch:
                cleaned.append(m)
            # else: orphan — drop
            continue
        if role == "assistant" and m.get("tool_calls"):
            in_batch = True
        else:
            in_batch = False
        cleaned.append(m)

    # Pass 2: drop assistant tool_calls messages that have NO following
    # tool response (dangling) — walk backwards so we know what follows.
    out: List[Dict] = []
    for i, m in enumerate(cleaned):
        if m.get("role") == "assistant" and m.get("tool_calls"):
            nxt = cleaned[i + 1] if i + 1 < len(cleaned) else None
            if not (nxt and nxt.get("role") == "tool"):
                # Dangling tool_calls — keep the message but strip the
                # tool_calls so it's a plain assistant turn (preserves any
                # text content the model produced alongside the calls).
                m = {k: v for k, v in m.items() if k != "tool_calls"}
                # `B2471`: a list of parts is content; `.strip()` on it raised.
                content = m.get("content")
                if isinstance(content, str):
                    if not content.strip():
                        continue  # nothing left worth keeping
                elif not content:
                    continue
        out.append(m)
    return out


def _message_text_token_estimate(text: str) -> int:
    if not isinstance(text, str):
        return 4
    return estimate_text_tokens(text) + 4   # `B1944`: the shared estimate


# The words a cut leaves where it cut, by default: a person's pasted message.
PASTED_MESSAGE_CUT_NOTICE = (
    "\n\n[Notice: the pasted message was too large for this model's context "
    "window, so Pantheon kept the beginning and end.]"
)

#: `B1943`. What a tool result the trim cut says where it was cut: it is not a
#: pasted message (`B1107`: a cut says what it cut, in its own words).
TOOL_RESULT_CUT_NOTICE = (
    "\n\n[Notice: this tool result was too large for the model's context "
    "window, so Pantheon kept its beginning and end.]"
)

#: `B1943`. What another message of a turn's newest round says where the trim
#: cut it: the model's own call, when it carried more than fits (a file body).
ROUND_MESSAGE_CUT_NOTICE = (
    "\n\n[Notice: this message was too large for the model's context window, "
    "so Pantheon kept its beginning and end.]"
)


def _truncate_text_to_token_budget(text: str, token_budget: int, *,
                                   notice: str = PASTED_MESSAGE_CUT_NOTICE) -> str:
    """Trim a too-large current user message instead of dropping it entirely.

    `notice` is what the cut says where it cut. `B1107`: auto-memory's
    transcript cuts a long reply with this same rule and says so in its own
    words — a reply is not a pasted message (`Law 10`)."""
    if token_budget <= 32:
        return "[Current user message omitted: it exceeded the model context window.]"

    if not isinstance(text, str):
        # This helper is typed/used as text downstream, so return an empty
        # string rather than the raw non-string (which would move the crash
        # into the caller that concatenates/measures the result).
        return ""
    # `B1944`. Dense text (Chinese, Japanese, Korean) costs about a token a
    # character, so it is cut to what the shared estimate says fits; sized at
    # 0.3 below, the cut kept about three times that. Text without dense
    # characters is estimated at 0.3 either way and takes the rule below.
    if estimate_text_tokens(text) > int(len(text) * 0.3):
        return _dense_text_cut(text, token_budget - 16, notice)
    # Match src.model_context.estimate_tokens' rough chars * 0.3 estimate.
    max_chars = max(200, int((token_budget - 16) / 0.3))
    if len(text) <= max_chars:
        return text

    keep_chars = max(200, max_chars - len(notice))
    head_len = max(100, int(keep_chars * 0.7))
    tail_len = max(80, keep_chars - head_len)
    return text[:head_len].rstrip() + notice + "\n\n" + text[-tail_len:].lstrip()


def _dense_text_cut(text: str, room: int, notice: str) -> str:
    """`B1944`. `text` whole when the shared estimate says it fits `room`, or
    else the most of its beginning and end that fits, around `notice`: seven
    parts head to three parts tail, as the rule for other text keeps."""
    if estimate_text_tokens(text) <= room:
        return text

    def cut(keep: int) -> str:
        head = max(1, int(keep * 0.7))
        tail = keep - head
        return text[:head].rstrip() + notice + ("\n\n" + text[-tail:].lstrip() if tail > 0 else "")

    low, high, best = 1, len(text) - 1, 1
    while low <= high:
        keep = (low + high) // 2
        if estimate_text_tokens(cut(keep)) <= room:
            best, low = keep, keep + 1
        else:
            high = keep - 1
    return cut(best)


def _truncate_tool_call_args(msg: Dict[str, Any], token_budget: int) -> Dict[str, Any]:
    """Shrink oversized assistant ``tool_calls`` arguments to fit ``token_budget``.

    A tool-only turn persists ``content=None`` with its whole payload in
    ``tool_calls[].function.arguments`` (e.g. a large create_document body), which
    the text-content truncation can't reach — so the message could stay over
    budget and the upstream call would 400. Replace each argument string that
    overflows its share of the budget with a small valid-JSON placeholder,
    preserving ``id``/``type``/``function.name`` so tool/result pairing and
    provider validation are unaffected. Returns msg unchanged when there is
    nothing oversized.
    """
    tool_calls = msg.get("tool_calls")
    if not isinstance(tool_calls, list) or not tool_calls:
        return msg
    # Budget left after whatever content survived (estimate_tokens counts tool
    # arguments too, so measure content alone here).
    content_tokens = estimate_tokens([{"role": msg.get("role", "assistant"), "content": msg.get("content")}])
    per_call = max(16, (max(0, token_budget - content_tokens)) // len(tool_calls))
    new_calls = []
    changed = False
    for tc in tool_calls:
        fn = tc.get("function") if isinstance(tc, dict) else None
        args = fn.get("arguments") if isinstance(fn, dict) else None
        if isinstance(args, str) and estimate_text_tokens(args) > per_call:   # `B1944`
            new_fn = dict(fn)
            new_fn["arguments"] = json.dumps({"_truncated_for_context": len(args)})
            new_tc = dict(tc)
            new_tc["function"] = new_fn
            new_calls.append(new_tc)
            changed = True
        else:
            new_calls.append(tc)
    if not changed:
        return msg
    out = dict(msg)
    out["tool_calls"] = new_calls
    return out


def _truncate_message_to_token_budget(msg: Dict[str, Any], token_budget: int, *,
                                      notice: str = PASTED_MESSAGE_CUT_NOTICE) -> Dict[str, Any]:
    """Return a copy of msg whose text content (and tool-call args) fit token_budget.

    `notice` is what the cut says where it cut (`B1107`); a tool result passes
    its own (`B1943`, `TOOL_RESULT_CUT_NOTICE`)."""
    out = dict(msg)
    content = out.get("content", "")
    if isinstance(content, str):
        out["content"] = _truncate_text_to_token_budget(content, token_budget, notice=notice)
    elif isinstance(content, list):
        remaining = token_budget
        new_content = []
        for item in content:
            if not isinstance(item, dict) or item.get("type") != "text":
                new_content.append(item)
                continue
            text = item.get("text", "")
            truncated = _truncate_text_to_token_budget(text, remaining, notice=notice)
            cloned = dict(item)
            cloned["text"] = truncated
            new_content.append(cloned)
            remaining -= _message_text_token_estimate(truncated)
        out["content"] = new_content
    # A tool-only turn (content=None) carries its payload in tool_calls args,
    # which the branches above can't shrink — handle it so the message can fit.
    return _truncate_tool_call_args(out, token_budget)


#: `B1425`. Pantheon's own context blocks, by `own_context_message`'s source,
#: that are dropped whole before the leading system prompt is truncated.
SHED_BEFORE_THE_PROMPT = frozenset({"skills"})

#: What the leading system message is cut to when nothing else makes room, and
#: what the cut says where it cut. `B1651`: also the least the person's message
#: is shortened to before the instructions are cut at all.
PROMPT_CUT_CHARS = 2000
PROMPT_CUT_NOTICE = "\n[System prompt truncated for context limits]"


#: `B2133`. Where a held trim brings the request down to, as a share of the
#: budget, so the next rounds' results fit without moving the cut again.
TRIM_HOLD_WATERMARK = 0.7


def _is_plain_turn(m: Dict) -> bool:
    """`B2133`. A turn of the chat itself: not a system message, not one the
    turn is built around (`_protected`), and not context a source framed into
    the conversation (memory, references, attachments), which keep the
    trimmer's old rule (`B1425`, `B1651`)."""
    if m.get("role") == "system" or m.get("_protected"):
        return False
    if (m.get("metadata") or {}).get("source"):
        return False
    from src.prompt_security import is_framed_context_content
    return not is_framed_context_content(m.get("content"))


def _drop_leading_prior(messages: List[Dict], count: int) -> List[Dict]:
    """`B2133`. `messages` without the first `count` plain turns before the
    person's latest message; never that message or anything after it."""
    convo = [m for m in messages if m.get("role") != "system" and not m.get("_protected")]
    theirs = _the_persons_message(convo)
    drop, seen = set(), 0
    for m in messages:
        if m is theirs or seen >= count:
            break
        if _is_plain_turn(m):
            drop.add(id(m))
            seen += 1
    return _sanitize_tool_messages([m for m in messages if id(m) not in drop])


#: `B2135`. What an earlier tool result of this turn is sent as once the turn
#: has outgrown its room: the call stays, so the model knows what it ran.
RESULT_LEFT_OUT_NOTICE = ("[An earlier tool result of this turn, {chars:,} characters, "
                          "left out to make room. Call the tool again if it is needed.]")


def _turn_results_before_the_newest_round(messages: List[Dict]) -> List[Dict]:
    """`B2135`. This turn's tool results, oldest first, not counting the newest
    round's: the ones the model has already read and acted on."""
    convo = [m for m in messages if m.get("role") != "system" and not m.get("_protected")]
    theirs = _the_persons_message(convo)
    if theirs is None:
        return []
    at = next(i for i, m in enumerate(messages) if m is theirs)
    after = messages[at + 1:]
    last_call = max((i for i, m in enumerate(after) if m.get("role") == "assistant"), default=-1)
    return [m for m in after[:max(last_call, 0)]
            if _is_tool_result(m) and isinstance(m.get("content"), str)
            and not str(m.get("content")).startswith("[An earlier tool result of this turn")]


def _stub_turn_results(messages: List[Dict], count: int) -> List[Dict]:
    """`B2135`. `messages` with the first `count` of this turn's earlier tool
    results sent as `RESULT_LEFT_OUT_NOTICE`."""
    stub = {id(m) for m in _turn_results_before_the_newest_round(messages)[:count]}
    if not stub:
        return messages
    return [dict(m, content=RESULT_LEFT_OUT_NOTICE.format(chars=len(m["content"])))
            if id(m) in stub else m for m in messages]


def trim_for_context(messages: List[Dict], context_length: int, reserve_tokens: int = 512,
                     *, hold: Optional[Dict[str, Any]] = None) -> List[Dict]:
    """Trim system messages to fit within context_length.

    For small-context models, progressively strips:
    1. RAG/memory system messages (keep preset system prompt)
    2. Older conversation turns
    Reserves space for the response. The skills block (`B1425`) and then the
    middle of the person's message (`B1651`) give way before the leading
    system prompt is cut. A compaction summary is kept with the leading
    prompt, and the turns are trimmed around the person's latest message,
    which is cut last and never dropped (`B1943`).

    `B2133`. Turns before the person's latest message go before the
    instructions or the person's own words are cut. ``hold`` is the agent
    loop's per-turn record: when given, the turns dropped and the extra system
    messages kept are decided once and kept for the rounds after, and a drop
    goes down to `TRIM_HOLD_WATERMARK` of the budget rather than just under it,
    so the request keeps the same beginning, and a local server keeps its
    cached prefix, until the turn outgrows the room again.
    """
    budget = context_length - reserve_tokens
    if hold is not None and hold.get("prior_dropped"):
        messages = _drop_leading_prior(messages, int(hold["prior_dropped"]))
    if hold is not None and hold.get("results_left_out"):
        messages = _stub_turn_results(messages, int(hold["results_left_out"]))
    used = estimate_tokens(messages)
    if used <= budget:
        return messages

    logger.info(f"Trimming messages: {used} tokens > {budget} budget (ctx={context_length})")

    # Separate system messages from conversation.
    # Messages marked _protected (e.g. active document) are never trimmed.
    system_msgs = []
    protected_msgs = []
    convo_msgs = []
    for msg in messages:
        if msg.get("_protected"):
            protected_msgs.append(msg)
        elif msg.get("role") == "system":
            system_msgs.append(msg)
        else:
            convo_msgs.append(msg)

    # Protected messages count toward budget but are never dropped
    protected_tokens = estimate_tokens(protected_msgs)
    budget -= protected_tokens

    # Priority: keep first system msg (preset prompt), drop others (memory, RAG, memo).
    # Exception: a research-spinoff primer (the seeded report that grounds a
    # "Discuss" chat) must never be dropped — it is the conversation's whole
    # knowledge base. Treat any system message carrying research_spinoff_from
    # metadata as essential alongside the leading system prompt.
    def _is_research_primer(m):
        return bool((m.get("metadata") or {}).get("research_spinoff_from"))
    _primers = [m for m in system_msgs if _is_research_primer(m)]
    # `B1943`. So is a compaction summary: it stands for every message it
    # replaced, and as an extra system message it was the first thing dropped,
    # so the turn right after a compaction lost what the compaction kept.
    _summaries = [m for m in system_msgs
                  if not _is_research_primer(m) and _is_summary_message(m)]
    _non_primer = [m for m in system_msgs
                   if not _is_research_primer(m) and not _is_summary_message(m)]
    essential_system = (_non_primer[:1] if _non_primer else []) + _primers + _summaries
    extra_system = _non_primer[1:]

    # `B2133`. Extras the turn already settled stay settled: an extra that
    # comes back or goes away mid-turn changes the system prompt itself.
    if hold is not None and "extras" in hold:
        extra_system = extra_system[:int(hold["extras"])]
        essential_system = essential_system + extra_system
        extra_system = []

    # Try dropping extra system messages one by one (from the end)
    trimmed = essential_system + convo_msgs
    if estimate_tokens(trimmed) <= budget:
        # Dropping extras was enough — try adding back some
        result = list(essential_system)
        for msg in extra_system:
            candidate = result + [msg] + convo_msgs
            if estimate_tokens(candidate) <= budget:
                result.append(msg)
            else:
                break
        if hold is not None and "extras" not in hold:
            hold["extras"] = len(result) - len(essential_system)
        return _sanitize_tool_messages(result + protected_msgs + convo_msgs)
    if hold is not None and "extras" not in hold:
        hold["extras"] = 0

    # `B1425`. Before the instructions every tool is called by are cut, shed the
    # skills block. It is reference — a catalogue and matched procedures, each
    # one fetchable again by name — and the leading system message is what makes
    # any tool callable at all. Measured 2026-10-22 under the default 6,000-token
    # agent budget: with the workstation's shipped skills matched, the fenced
    # prompt was cut to its first 2,000 characters and the `computer` tool's own
    # section went with it, while 10,319 characters of procedures about that
    # tool were kept.
    #
    # Only when that is what saves the prompt: if the prompt is cut either way,
    # the block stays, as it always has — shedding it then would lose both.
    shed_ids = {id(m) for m in convo_msgs
                if (m.get("metadata") or {}).get("source") in SHED_BEFORE_THE_PROMPT}
    if shed_ids:
        without = [m for m in convo_msgs if id(m) not in shed_ids]
        if estimate_tokens(essential_system + without) <= budget:
            logger.info("Shed %d reference message(s) so the system prompt fits uncut",
                        len(shed_ids))
            return _sanitize_tool_messages(essential_system + protected_msgs + without)

    # `B2133`. Then the turns before the person's latest message, oldest
    # first, before their message or the instructions are cut. Measured on
    # `fix/agent-lean-turn` (a 9,000-character prompt, a 60-message chat, one
    # 6,000-character tool result a round, a 20,000-token budget): the prompt
    # was cut to 2,045 characters while every old turn was still sent, and the
    # first message after it moved every round, so a local server re-read the
    # whole request each time.
    kept_convo = [m for m in convo_msgs if id(m) not in shed_ids]
    theirs_now = _the_persons_message(kept_convo)
    if theirs_now is not None:
        at = next(i for i, m in enumerate(kept_convo) if m is theirs_now)
        prior = [m for m in kept_convo[:at] if _is_plain_turn(m)]
        if prior:
            target = budget if hold is None else int(budget * TRIM_HOLD_WATERMARK)
            dropped_ids: set = set()

            def _without_dropped():
                return [m for m in kept_convo if id(m) not in dropped_ids]

            while len(dropped_ids) < len(prior) and estimate_tokens(
                    essential_system + protected_msgs + _without_dropped()) > target:
                dropped_ids.add(id(prior[len(dropped_ids)]))
            fitted = _sanitize_tool_messages(essential_system + protected_msgs + _without_dropped())
            done = estimate_tokens(fitted) <= budget
            if hold is not None and dropped_ids and (done or len(dropped_ids) == len(prior)):
                hold["prior_dropped"] = int(hold.get("prior_dropped") or 0) + len(dropped_ids)
            if done:
                logger.info("Dropped %d earlier message(s) so the instructions fit uncut",
                            len(dropped_ids))
                return fitted
            convo_msgs = [m for m in convo_msgs if id(m) not in dropped_ids]

        # `B2135`. Then this turn's earlier tool results — read and acted on
        # already — before the person's message or the instructions are cut,
        # oldest first, each call kept. Held like the turns above, so a long
        # turn moves its beginning once in a while, not every round.
        if not prior or len(dropped_ids) == len(prior):
            target = budget if hold is None else int(budget * TRIM_HOLD_WATERMARK)
            current = [m for m in convo_msgs if id(m) not in shed_ids]
            earlier = _turn_results_before_the_newest_round(current)
            n = 0
            shaped = current
            while n < len(earlier) and estimate_tokens(essential_system + protected_msgs + shaped) > target:
                n += 1
                shaped = _stub_turn_results(current, n)
            # Only when that is what saves the instructions (`B1425`'s rule):
            # if they are cut either way, the results stay as they were sent and
            # the steps below give way as before (`B2137`; a turn resumed after
            # an approval was sent its first result as the notice and its
            # instructions cut all the same).
            if n:
                fitted = _sanitize_tool_messages(essential_system + protected_msgs + shaped)
                if estimate_tokens(fitted) <= budget:
                    if hold is not None:
                        hold["results_left_out"] = int(hold.get("results_left_out") or 0) + n
                    logger.info("Left out %d earlier tool result(s) of this turn so the instructions fit uncut", n)
                    return fitted

    # `B1651`. Then the person's message gives way, before the instructions do.
    # Measured through `/api/chat_stream` (`B1572`'s turn: an Agent-mode turn
    # on a window nothing proves, 24,000 characters of attachments against the
    # 6,000-token budget): the cut below took the agent's instructions from
    # 7,173 characters to their first 2,000 — its tool rules with them — while
    # 14,478 characters of the attachments were still sent. The message keeps
    # its beginning and end and says so (`PASTED_MESSAGE_CUT_NOTICE`), and no
    # less than the instructions would have kept; the memory and the turns
    # before it keep the trimmer's old rule, as `B1425` left them. Only when
    # that is what saves the instructions: if they are cut either way, the
    # message is not shortened twice.
    shortened = _the_persons_message_shortened(
        essential_system, [m for m in convo_msgs if id(m) not in shed_ids], budget)
    if shortened is not None:
        logger.info("Shortened the person's message so the system prompt fits uncut")
        return _sanitize_tool_messages(essential_system + protected_msgs + shortened)

    # Still too big — truncate the first system message (but keep more than 500 chars)
    if essential_system:
        # A merged role or mode directive can be longer than the generic
        # prefix cut. Where it fits with the task, give up earlier rounds
        # before cutting either. The newest tool result still travels with
        # its call through the existing request-and-rounds policy.
        first = essential_system[0]
        if first.get("_agent_base_message") or first.get("_agent_directive"):
            theirs = _the_persons_message(convo_msgs)
            if theirs is not None and estimate_tokens(essential_system + [theirs]) <= budget:
                kept = _the_request_and_its_rounds(essential_system, convo_msgs, theirs, budget)
                return _sanitize_tool_messages(essential_system + protected_msgs + kept)
        sys_text = first.get("content", "")
        if len(sys_text) > PROMPT_CUT_CHARS:
            truncated_system = dict(essential_system[0])
            truncated_system["content"] = sys_text[:PROMPT_CUT_CHARS] + PROMPT_CUT_NOTICE
            essential_system[0] = truncated_system
            trimmed = essential_system + convo_msgs
            if estimate_tokens(trimmed) <= budget:
                return _sanitize_tool_messages(essential_system + protected_msgs + convo_msgs)

    # `B1943`. Still too big: keep the person's latest request. In an agent
    # round the newest message is a tool result, not the person's message, and
    # the rule below anchored on the newest, so the question was the first
    # thing dropped: measured on the default 6,000-token budget, one 30,000-
    # character `web_fetch` left the model the system prompt alone (native
    # tools) or the page without the question (fenced tools). Now the turns
    # before the person's message go first, then this turn's oldest tool rounds,
    # each whole, then the newest round is cut with the room going to its
    # results, and the person's message is cut last and never dropped.
    theirs = _the_persons_message(convo_msgs)
    if theirs is not None:
        kept = _the_request_and_its_rounds(essential_system, convo_msgs, theirs, budget)
        result = _sanitize_tool_messages(essential_system + protected_msgs + kept)
        logger.info(f"Trimmed to {estimate_tokens(result)} tokens ({len(result)} messages)")
        return result

    # Still too big — drop older conversation turns BUT always keep the current
    # user turn. If a pasted message alone exceeds the model context, truncate
    # that message with a visible notice instead of dropping it; otherwise the
    # model appears to "ignore" large pastes because it never receives them.
    # Hermes-style: recent context matters more than old context.
    PROTECT_RECENT = 10
    current_msg = convo_msgs[-1:] if convo_msgs else []
    prior_convo = convo_msgs[:-1] if convo_msgs else []
    if len(prior_convo) >= PROTECT_RECENT:
        old_msgs = prior_convo[:-(PROTECT_RECENT - 1)]
        recent_msgs = prior_convo[-(PROTECT_RECENT - 1):] + current_msg
        while old_msgs and estimate_tokens(essential_system + old_msgs + recent_msgs) > budget:
            old_msgs.pop(0)
        convo_msgs = old_msgs + recent_msgs
    else:
        convo_msgs = prior_convo + current_msg
        while prior_convo and estimate_tokens(essential_system + prior_convo + current_msg) > budget:
            prior_convo.pop(0)
        convo_msgs = prior_convo + current_msg

    # If the current message itself is too large, shrink only that message.
    if current_msg and estimate_tokens(essential_system + protected_msgs + convo_msgs) > budget:
        prefix = essential_system + protected_msgs + convo_msgs[:-1]
        available_for_current = max(64, budget - estimate_tokens(prefix))
        convo_msgs[-1] = _truncate_message_to_token_budget(convo_msgs[-1], available_for_current)

    result = _sanitize_tool_messages(essential_system + protected_msgs + convo_msgs)
    logger.info(f"Trimmed to {estimate_tokens(result)} tokens ({len(result)} messages)")
    return result


def _the_persons_message_shortened(essential_system: List[Dict], convo_msgs: List[Dict],
                                   budget: int) -> Optional[List[Dict]]:
    """`B1651`. `convo_msgs` with the person's message shortened so that the
    leading system message fits whole, or `None` when that is not what saves
    it: the instructions are short enough never to be cut, there is no message
    of the person's, or it would have to keep less than `PROMPT_CUT_CHARS`
    (or all of itself, when it is shorter) to fit."""
    if not essential_system:
        return None
    if len(_content_as_text(essential_system[0].get("content"))) <= PROMPT_CUT_CHARS:
        return None
    theirs = _the_persons_message(convo_msgs)
    if theirs is None:
        return None
    at = next(i for i, m in enumerate(convo_msgs) if m is theirs)
    room = budget - estimate_tokens(essential_system + convo_msgs[:at] + convo_msgs[at + 1:])
    if room <= 0:
        return None
    shorter = _truncate_message_to_token_budget(theirs, room)
    kept = convo_msgs[:at] + [shorter] + convo_msgs[at + 1:]
    whole = len(_content_as_text(theirs.get("content")))
    if len(_content_as_text(shorter.get("content"))) < min(whole, PROMPT_CUT_CHARS):
        return None
    if estimate_tokens(essential_system + kept) > budget:
        return None
    return kept


def _is_summary_message(message: Dict) -> bool:
    """`B1943`. A compaction summary as the model is sent it: a `system`
    message flagged `compacted`, or one that starts with the summary row's
    words (`maybe_compact`'s own summary carries no metadata)."""
    if message.get("role") != "system":
        return False
    return is_compaction_summary(message) or _content_as_text(
        message.get("content")).startswith(SUMMARY_ROW_PREFIX)


def _is_tool_result(message: Dict) -> bool:
    """`B1943`. A tool's output as the agent loop sends it: a native `tool`
    message, or the fenced path's `user` envelope, which carries a
    `metadata.source`."""
    if message.get("role") == "tool":
        return True
    return message.get("role") == "user" and bool((message.get("metadata") or {}).get("source"))


def _the_request_and_its_rounds(essential_system: List[Dict], convo_msgs: List[Dict],
                                theirs: Dict, budget: int) -> List[Dict]:
    """`B1943`. `convo_msgs` brought under `budget` around `theirs`, the
    person's latest message. What gives way, in order: the messages before
    it, oldest first; this turn's oldest tool rounds (an assistant message
    and the results that follow it), each whole, never the newest; what is
    left of the rounds, cut so that a small call keeps its size and the room
    goes to the results (`_the_round_cut`); and last the person's message,
    cut but never dropped."""
    def over(kept):
        return estimate_tokens(essential_system + kept) > budget

    at = next(i for i, m in enumerate(convo_msgs) if m is theirs)
    prior, after = list(convo_msgs[:at]), convo_msgs[at + 1:]
    while prior and over(prior + [theirs] + list(after)):
        prior.pop(0)

    rounds: List[List[Dict]] = []
    for message in after:
        if not rounds or message.get("role") == "assistant":
            rounds.append([message])
        else:
            rounds[-1].append(message)
    while len(rounds) > 1 and over(prior + [theirs] + [m for r in rounds for m in r]):
        rounds.pop(0)
    after = _sanitize_tool_messages([m for r in rounds for m in r])

    if after and over(prior + [theirs] + after):
        after = _the_round_cut(after, budget - estimate_tokens(essential_system + prior + [theirs]))
    if over(prior + [theirs] + after):
        room = budget - estimate_tokens(essential_system + prior + after)
        theirs = _truncate_message_to_token_budget(theirs, max(64, room))
    return prior + [theirs] + after


def _the_round_cut(messages: List[Dict], room: int) -> List[Dict]:
    """`B1943`. `messages` (what is left of this turn's rounds) cut to fit
    `room`, each message keeping at most a fair share (`_fair_share`), so a
    small call keeps all of itself and the room goes to the results. A call
    larger than its share gives way first: its arguments become the
    placeholder `_truncate_tool_call_args` leaves, its text keeps its
    beginning and end (`ROUND_MESSAGE_CUT_NOTICE`). The tool results then
    share what is left, each cut saying it is a tool result
    (`TOOL_RESULT_CUT_NOTICE`)."""
    sizes = [estimate_tokens([m]) for m in messages]
    results = {i for i, m in enumerate(messages)
               if _is_tool_result(m) and isinstance(m.get("content"), str)}
    out = list(messages)
    level = _fair_share(sizes, room)
    if level is None:
        return out
    for i, message in enumerate(messages):
        if i not in results and sizes[i] > level:
            out[i] = _truncate_message_to_token_budget(message, level,
                                                       notice=ROUND_MESSAGE_CUT_NOTICE)
    left = room - estimate_tokens([m for i, m in enumerate(out) if i not in results])
    level = _fair_share([sizes[i] for i in results], left)
    for i in results if level is not None else ():
        if sizes[i] > level:
            out[i] = _truncate_message_to_token_budget(messages[i], level,
                                                       notice=TOOL_RESULT_CUT_NOTICE)
    return out


def _fair_share(sizes: List[int], room: int) -> Optional[int]:
    """`B1943`. The most any one of `sizes` may keep so that together they fit
    `room`, each smaller one keeping all of itself and leaving the rest of its
    share to the others; `None` when they all fit. Never under 64, so a cut
    still keeps a beginning and an end."""
    left, waiting = room, sorted(sizes)
    while waiting:
        share = left // len(waiting)
        if waiting[0] > share:
            return max(64, share)
        left -= waiting.pop(0)
    return None


async def maybe_compact(
    session,
    endpoint_url: str,
    model: str,
    messages: List[Dict],
    headers: Optional[Dict] = None,
    owner: Optional[str] = None,
    *,
    persist: bool = True,
    compaction_state: Optional[Dict[str, Any]] = None,
    budget: Optional[int] = None,
    overhead_tokens: int = 0,
) -> tuple:
    """Check context usage and compact if above threshold.

    Returns (messages, context_length, was_compacted).

    `B2134`. ``budget`` is the room the request may use, when the caller knows
    a smaller one than the window (the agent's input budget): the fill is
    measured against it, with ``overhead_tokens`` (the agent's own prompt,
    which ``messages`` does not carry yet) counted in. Measured on
    `fix/agent-lean-turn`: compaction measured the chat against the window
    while the trim measured the request against the agent budget, so on an
    agent turn the trim bound first and compaction did not fire at all.

    What is kept word for word is the person's latest message and what follows
    it, and the newest messages before it that fit `COMPACT_TAIL_SHARE` of the
    room; everything older, an earlier summary merged in, becomes one keyed
    state record of `SUMMARY_OF_REPLACED` of its size (`SELF_SUMMARY_SYSTEM_PROMPT`).
    """
    # `B1598`. A cache miss reads the endpoint table and may ask the server:
    # a worker thread's work, as `llm_core`'s own reads are (`B1588`).
    context_length = await asyncio.to_thread(get_context_length, endpoint_url, model)
    used = estimate_tokens(messages)
    room = int(budget) if budget and budget > 0 else context_length
    filled = used + max(0, int(overhead_tokens or 0))
    pct = (filled / room) * 100 if room else 0

    if pct < COMPACT_THRESHOLD * 100:
        return messages, context_length, False

    logger.info(
        f"Context at {pct:.1f}% ({filled}/{room} tokens) — compacting"
    )

    # Split into system preface and conversation
    system_msgs = []
    kept = []
    convo_msgs = []
    for msg in messages:
        if msg.get("role") == "system":
            system_msgs.append(msg)
        elif msg.get("_protected") and msg.get("_agent_scope"):
            # The current, authorized map belongs to this request alone. It is
            # neither conversation history nor input to a persisted summary.
            kept.append(msg)
        elif msg.get("_protected") and (msg.get("metadata") or {}).get("research_spinoff_from"):
            # `B1955`. A Discuss chat's report, read out of its system primer
            # row as untrusted context (`Session.get_context_messages`): kept
            # whole beside the system messages, never summarised, and not a
            # stored row of its own, so it is not counted in `split_point`.
            kept.append(msg)
        else:
            convo_msgs.append(msg)

    if len(convo_msgs) < 4:
        return messages, context_length, False

    # `B2134`. Where the verbatim tail starts: at the person's latest message,
    # then back over the newest messages that fit the tail's share — never
    # starting on a tool result without the call it answers.
    theirs = _the_persons_message(convo_msgs)
    if theirs is None:
        split_point = len(convo_msgs) // 2
    else:
        split_point = next(i for i, m in enumerate(convo_msgs) if m is theirs)
        tail_room = min(int(room * COMPACT_TAIL_SHARE), COMPACT_TAIL_CAP)
        spent = 0
        while split_point > 0:
            cost = estimate_tokens([convo_msgs[split_point - 1]])
            if spent + cost > tail_room:
                break
            spent += cost
            split_point -= 1
        while split_point < len(convo_msgs) and convo_msgs[split_point].get("role") == "tool":
            split_point += 1
    if split_point < 2:
        return messages, context_length, False
    older = convo_msgs[:split_point]
    recent = convo_msgs[split_point:]

    # `B2134`. An earlier summary is merged into this one, not kept beside it:
    # each compaction used to add one more.
    earlier = [m for m in system_msgs if _is_summary_message(m)]
    keep_system = [m for m in system_msgs if not _is_summary_message(m)]
    compaction_count = len(earlier)
    older_tokens = estimate_tokens(older)
    summary_tokens = max(SUMMARY_MIN_TOKENS,
                         min(SUMMARY_MAX_TOKENS, int(older_tokens * SUMMARY_OF_REPLACED)))

    # Use utility model if configured, otherwise fall back to session model
    # `B1598`: the endpoint rows, read in a worker thread — compaction runs
    # inside the chat routes, on the event loop.
    util_url, util_model, util_headers = await asyncio.to_thread(resolve_endpoint, "utility", owner=owner)
    compact_url = util_url or endpoint_url
    compact_model = util_model or model
    compact_headers = util_headers if util_url else headers

    prompt = SELF_SUMMARY_SYSTEM_PROMPT.replace(
        "{count}", str(len(older))
    ).replace(
        "{n}", str(compaction_count + 1)
    ).replace("{budget}", str(summary_tokens))
    # `B1731`. gpt-oss reads its reasoning effort from the system message, and
    # its reasoning comes out of the same `max_tokens` as the summary.
    _reasons = "gpt-oss" in (compact_model or "").lower()
    if _reasons:
        prompt = "Reasoning: low\n\n" + prompt
    max_tokens = int(summary_tokens * 1.5) + (1024 if _reasons else 256)
    # `B2134`. Each message in full where the summariser's window has room
    # (`build_summary_source`), not each cut to its first 2,000 characters.
    if (compact_url, compact_model) == (endpoint_url, model):
        summariser_window = context_length
    else:
        try:
            summariser_window = await asyncio.to_thread(get_context_length, compact_url, compact_model)
        except Exception:
            summariser_window = 0
    summariser_window = int(summariser_window or 0) or UNKNOWN_SUMMARIZER_WINDOW
    source_room = max(500, summariser_window - max_tokens - int(len(prompt) * 0.3) - 128)
    convo_text = build_summary_source(
        [dict(m, metadata=dict(m.get("metadata") or {}, compacted=True)) for m in earlier]
        + older, source_room)
    summary_messages = [
        {"role": "system", "content": prompt},
        {"role": "user", "content": convo_text},
    ]

    try:
        summary = await llm_call_async(
            compact_url,
            compact_model,
            summary_messages,
            temperature=0.2,
            max_tokens=max_tokens,
            headers=compact_headers,
            timeout=30,
        )
    except Exception as e:
        logger.error(f"Compaction summary failed: {e}")
        # Degrade gracefully: keep the conversation intact rather than
        # silently dropping the older half. was_compacted=False signals the
        # caller nothing was summarized; trim_for_context handles length.
        return messages, context_length, False
    summary = clean_model_summary(summary if isinstance(summary, str) else "")
    if not summary.strip():
        # `B1731`. A model that spent its whole reply reasoning answers with no
        # summary; replacing the older half with nothing would lose it.
        logger.error("Compaction summary was empty; keeping the conversation as it was")
        return messages, context_length, False
    summary = _fit_to_tokens(summary, summary_tokens)

    summary_msg = {
        "role": "system",
        "content": f"[Conversation summary — earlier messages were compacted]\n{summary}",
    }

    compacted = keep_system + kept + [summary_msg] + recent   # `B1955`: `kept`
    new_used = estimate_tokens(compacted)

    # Update session history to match. Pass len(system_msgs) so the
    # recent_history slice in _update_session_history uses the correct
    # offset — session.history INCLUDES the system messages, but
    # split_point is indexed against convo_msgs which does NOT. Without
    # this, the slice drops the leading system message(s).
    if compaction_state is not None:
        compaction_state.update({
            "split_point": split_point,
            "summary": summary,
            "system_msg_count": len(system_msgs),
            "merged_earlier": bool(earlier),   # `B2134`
            "applied": False,
            # `B921`. What this compaction measured, in `shaping_stats` shape
            # (`routes/chat_helpers.py`): the list it was handed and the list it
            # returns. The agent loop compacts through here when it shapes the
            # context itself, and its `compacted` notice had nothing to say but
            # `context_length`, because the plan it kept held the summary to
            # apply and not the two lists it was measured between.
            "messages_before": len(messages),
            "messages_after": len(compacted),
            "tokens_before": used,
            "tokens_after": new_used,
        })
    if persist:
        _update_session_history(session, split_point, summary, system_msg_count=len(system_msgs),
                                merged_earlier=bool(earlier))
        if compaction_state is not None:
            compaction_state["applied"] = True

    logger.info(
        f"Compacted: {used} -> {new_used} tokens "
        f"({len(older)} messages summarized, {len(recent)} kept)"
    )

    return compacted, context_length, True


def apply_compaction_state(session, compaction_state: Optional[Dict[str, Any]]) -> bool:
    """Persist a route-specific compaction after that route commits output.

    Candidate prompts may be compacted speculatively while an explicit
    foreground fallback chain is being tried.  Persisting at construction time
    would let an unavailable route rewrite history before another route answers,
    so callers hold this small plan and apply only the winning route's plan.
    """

    state = compaction_state if isinstance(compaction_state, dict) else None
    if not state or state.get("applied"):
        return False
    summary = state.get("summary")
    split_point = state.get("split_point")
    system_msg_count = state.get("system_msg_count", 0)
    if not isinstance(summary, str) or not isinstance(split_point, int):
        return False
    _update_session_history(
        session,
        split_point,
        summary,
        system_msg_count=system_msg_count if isinstance(system_msg_count, int) else 0,
        merged_earlier=bool(state.get("merged_earlier")),
    )
    state["applied"] = True
    return True


#: `P4-13`'s four figures for one shaping step, in `shaping_stats` order.
SHAPING_FIGURES = ("messages_before", "messages_after", "tokens_before", "tokens_after")


def shaping_shrank(stats) -> bool:
    """`P4-13`. Did this shaping step actually remove anything?

    A `shaping_stats` dict whose after equals its before is a step that ran and
    changed nothing, and reporting it is how a reader learns to ignore the
    report. (`B921`: moved here from `routes/chat_routes.py`, which imports it
    under its old name, so the route and the agent loop ask one predicate.)
    """
    if not stats:
        return False
    return (
        (stats.get("messages_after") or 0) < (stats.get("messages_before") or 0)
        or (stats.get("tokens_after") or 0) < (stats.get("tokens_before") or 0)
    )


def compaction_figures(compaction_state: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    """`B921`. The figures `maybe_compact` recorded in a compaction plan, or
    `{}` when it recorded none (a plan made before `B921`, or a stand-in)."""
    state = compaction_state if isinstance(compaction_state, dict) else {}
    figures = {key: state[key] for key in SHAPING_FIGURES if isinstance(state.get(key), int)}
    return figures if len(figures) == len(SHAPING_FIGURES) else {}


def compacted_frame(context_length, stats=None) -> Dict[str, Any]:
    """`P4-13` / `B921`. The `compacted` event, as a dict: `context_length`, and
    in `data` the messages and tokens before and after when the step shrank
    anything. One builder for the route (`_compacted_event`) and the agent loop,
    which sent `context_length` alone. The reasons for the shape are
    `_compacted_event`'s."""
    data = {"context_length": context_length}
    if shaping_shrank(stats):
        data.update({key: stats.get(key) for key in SHAPING_FIGURES})
    return {"type": "compacted", "data": data, "context_length": context_length}


# ── `B1572` · what a trim left out, named ───────────────────────────────────
#
# `D-2026-10-29-01` §4, the owner: *"Keep 24k, name the cut."* An unproven
# window keeps the 24,000-character attachment allowance (`D-2026-08-26-06`), and
# 24,000 characters is ~7,200 tokens against Agent mode's 6,000-token input
# budget, so `trim_for_context` makes room. Measured through `/api/chat_stream`
# before this (an Agent-mode turn, a model whose window nothing proves, a saved
# memory and 24,000 characters of attachments): the request went from five
# messages to two — the saved memory, the uploads' list and the turn's note
# dropped, the instructions cut to 2,000 characters and the message itself to
# 14,478 of its 24,261 — and the person was told nothing; the turn even said
# which memories it had used. Now the trim's line says what it left out, live
# and on the saved reply.

#: The context blocks a person relies on, by the `metadata.source` they were
#: built with (`own_context_message` / `untrusted_context_message`), and the
#: words the line says for each. Matched as a prefix: the memory blocks are
#: `saved memory: pinned context` and `saved memory: retrieved context`.
TRIM_LEFT_OUT = (
    ("saved memory", "your saved memory"),
    ("retrieved documents", "the documents retrieved for it"),
    ("web search results", "the web search results"),
    ("prefetched search context", "the web search results"),
)

#: Said when the person's own message (with its attachments) was shortened to
#: fit — the trim keeps its beginning and end (`PASTED_MESSAGE_CUT_NOTICE`).
MESSAGE_CUT_WORDS = "the middle of your message"

#: `B2135`. Said when this turn's earlier tool results were sent as
#: `RESULT_LEFT_OUT_NOTICE`.
TURN_RESULTS_LEFT_OUT_WORDS = "earlier tool results of this turn"

#: `B2133`. Said when turns before the person's latest message were left out
#: so the instructions and their message fit whole (`B1572`: name the cut).
EARLIER_TURNS_WORDS = "the earlier part of this chat"

#: `B1651`. Said when the leading system message — the instructions the model
#: works by, an agent's tool rules among them — was cut to its first
#: `PROMPT_CUT_CHARS` to fit. It was cut and nothing said so.
PROMPT_CUT_WORDS = "the end of its instructions"

#: `B1943`. Said when a tool result was cut to fit (`TOOL_RESULT_CUT_NOTICE`),
#: so the line names what was cut instead of saying nothing, and the person's
#: message, which is cut last, is not blamed for it.
TOOL_RESULT_CUT_WORDS = "the middle of a tool result"


def _the_instructions(messages: List[Dict]) -> Optional[Dict]:
    """The leading system message, as `trim_for_context` picks it: the first
    `system` message that is neither protected nor a research primer."""
    for message in messages or []:
        if message.get("role") != "system" or message.get("_protected"):
            continue
        if (message.get("metadata") or {}).get("research_spinoff_from"):
            continue
        return message
    return None


def _the_persons_message(messages: List[Dict]) -> Optional[Dict]:
    """The last `user` message that is the person's own words: not a context
    block (`metadata.source`), not one the agent loop injected, and not the
    turn's application note (the date, `turn_note_message`)."""
    from src.prompt_security import is_turn_note_content

    for message in reversed(messages or []):
        if message.get("role") != "user" or message.get("_agent_injected"):
            continue
        if (message.get("metadata") or {}).get("source"):
            continue
        if is_turn_note_content(message.get("content")):
            continue
        return message
    return None


def trim_left_out(before: List[Dict], after: List[Dict]) -> List[str]:
    """`B1572`. What `trim_for_context` left out of `before` to give `after`
    that a person relies on, as the words the trim's line says, in order.

    The trim keeps the messages it keeps as the same objects, so a block is
    left out when it is in `before` and not in `after`. The person's message is
    the one the trim copies to shorten: said when the copy is shorter — and,
    `B1651`, so are the instructions, and, `B1943`, a tool result it cut."""
    kept = {id(message) for message in after or []}
    said: List[str] = []
    lead = _the_instructions(before)
    if lead is not None and id(lead) not in kept:
        now = _the_instructions(after)
        if now is None or (len(_content_as_text(now.get("content")))
                           < len(_content_as_text(lead.get("content")))):
            said.append(PROMPT_CUT_WORDS)
    for message in before or []:
        if id(message) in kept:
            continue
        source = str((message.get("metadata") or {}).get("source") or "")
        for prefix, words in TRIM_LEFT_OUT:
            if source.startswith(prefix) and words not in said:
                said.append(words)
    # `B2133`. Turns before the person's latest message that were left out.
    theirs_before = _the_persons_message(before)
    for message in before or []:
        if message is theirs_before:
            break
        if id(message) not in kept and _is_plain_turn(message):
            said.append(EARLIER_TURNS_WORDS)
            break
    # `B2135`. Earlier results of this turn sent as the left-out notice.
    if any(_is_tool_result(m) and str(m.get("content") or "").startswith("[An earlier tool result of this turn")
           for m in after or [] if id(m) not in {id(b) for b in before or []}):
        said.append(TURN_RESULTS_LEFT_OUT_WORDS)
    # `B1943`. A tool result the trim cut: a copy that carries the cut's notice.
    sent = {id(message) for message in before or []}
    results_cut = sum(1 for message in after or []
                      if id(message) not in sent and _is_tool_result(message)
                      and TOOL_RESULT_CUT_NOTICE in _content_as_text(message.get("content")))
    if results_cut:
        said.append(TOOL_RESULT_CUT_WORDS if results_cut == 1
                    else f"the middle of {results_cut} tool results")
    theirs = _the_persons_message(before)
    if theirs is not None and id(theirs) not in kept:
        now = _the_persons_message(after)
        if now is None or (len(_content_as_text(now.get("content")))
                           < len(_content_as_text(theirs.get("content")))):
            said.append(MESSAGE_CUT_WORDS)
    return said


def trimmed_frame(context_length, stats=None, left_out=None, *,
                  memories_left_out=None) -> Dict[str, Any]:
    """`B1572`. The `context_trimmed` event, as a dict: `context_length` and
    `P4-13`'s four figures in `data`, and `left_out` when the trim left out
    something `trim_left_out` names. One builder for the route's trim and the
    agent loop's, which said nothing at all; `compacted_frame`'s twin.

    `B1650`: and `memories_left_out`, the saved memories (`{id, text}`) no
    request of the turn carried, which the route takes off the turn's
    `memories_used` — the pill named a memory the model never received."""
    stats = stats or {}
    data = {"context_length": context_length}
    data.update({key: stats.get(key) for key in SHAPING_FIGURES})
    if left_out:
        data["left_out"] = list(left_out)
    if memories_left_out:
        data["memories_left_out"] = [{"id": m.get("id"), "text": m.get("text")}
                                     for m in memories_left_out]
    return {"type": "context_trimmed", "data": data}


def trim_metric_figures(stats, left_out=None) -> Dict[str, Any]:
    """`B1572`. A trim on the record a reply is saved from, under the keys the
    route has always saved its own with (`_apply_shaping_metrics`): the flag,
    the four figures, and `context_trim_left_out` when something was named.
    `{}` when the trim shrank nothing."""
    if not shaping_shrank(stats):
        return {}
    figures = {
        "context_trimmed": True,
        "context_messages_before_trim": stats.get("messages_before"),
        "context_messages_after_trim": stats.get("messages_after"),
        "context_tokens_before_trim": stats.get("tokens_before"),
        "context_tokens_after_trim": stats.get("tokens_after"),
    }
    if left_out:
        figures["context_trim_left_out"] = list(left_out)
    return figures


def compaction_metric_figures(stats) -> Dict[str, Any]:
    """`P4-13` / `B921`. A compaction's figures under the keys a turn's saved
    metrics carry them (`context_messages_before_compact` …), or `{}` when the
    step shrank nothing. The flag, `context_compacted`, is the caller's: a
    compaction that happened is said even when nothing measured it."""
    if not shaping_shrank(stats):
        return {}
    return {
        "context_messages_before_compact": stats.get("messages_before"),
        "context_messages_after_compact": stats.get("messages_after"),
        "context_tokens_before_compact": stats.get("tokens_before"),
        "context_tokens_after_compact": stats.get("tokens_after"),
    }


def apply_compaction_state_for_session(
    session_id: Optional[str],
    compaction_state: Optional[Dict[str, Any]],
) -> bool:
    """Resolve an in-memory session and apply a deferred compaction plan."""

    if not session_id:
        return False
    try:
        from core.models import get_session_manager_instance

        manager = get_session_manager_instance()
        session = manager.get_session(session_id) if manager else None
    except Exception:
        session = None
    return apply_compaction_state(session, compaction_state) if session else False


def _update_session_history(session, split_point: int, summary: str,
                            system_msg_count: int = 0, merged_earlier: bool = False):
    """Update the in-memory session history after compaction.

    `split_point` is the index in `convo_msgs` (system-stripped). The
    in-memory `session.history` includes leading system messages, so the
    actual recent-history slice starts at `system_msg_count + split_point`.
    Prepending `session.history[:system_msg_count]` to the new history
    preserves persona, preset, and RAG system messages that would
    otherwise be dropped.
    """
    if not session or not hasattr(session, "history"):
        return

    effective_split = system_msg_count + split_point
    if effective_split >= len(session.history):
        return

    # Keep the recent messages, prepend summary AND the leading system
    # messages so the system prompt survives compaction.
    system_prefix = list(session.history[:system_msg_count])
    if merged_earlier:
        # `B2134`. The new summary carries the earlier one's facts.
        system_prefix = [r for r in system_prefix if not is_compaction_summary(r)]
    recent_history = session.history[effective_split:]
    summary = normalize_compaction_summary(summary)
    summary_msg = ChatMessage(
        role="system",
        content=f"[Conversation summary]\n{summary}",
        metadata={"compacted": True, "summarized_count": split_point},
    )
    new_history = system_prefix + [summary_msg] + recent_history
    try:
        from core.models import get_session_manager_instance
        manager = get_session_manager_instance()
    except Exception:
        manager = None
    if manager and getattr(session, "id", None):
        if manager.replace_messages(session.id, new_history):
            return
    session.history = new_history


# ── `B1731` · compacting a chat when the person asks ────────────────────────
#
# Measured from the owner's context wheel, 2026-11-01: gpt-oss-20b on LM
# Studio, a 6,000-token window, seven messages, the chat 1.1K of it (18%), and
# *Compacting* ending in *Compact failed*. Three things made the button do
# nothing or fail:
#
#   1. the summary was asked of a local reasoning model with 30 seconds and
#      1,024 tokens, retried three times — a gpt-oss that reasons first runs
#      out of either, and the route answered 502 with nothing changed;
#   2. the tail it kept was a fixed four to eight messages, so a short chat
#      kept four of its seven verbatim and the share hardly moved;
#   3. the summary template asked for up to 1,000 tokens whatever it replaced,
#      so three short messages could come back LONGER than they were.
#
# Now the cut is sized to the window: the conversation is brought down to
# `CHAT_TARGET_SHARE` of the window the wheel draws (and never above
# `CHAT_TARGET_OF_CHAT` of what it was, so a press always cuts). Most of that
# goes to a dense summary of everything older, written from the messages'
# FULL text (the old path cut each to 2,000 characters before the summariser
# saw it), with any earlier summary merged rather than lost; the rest keeps the
# newest messages word for word. If the model cannot write the summary in time,
# Pantheon condenses the older messages itself and says so — the button never
# answers "failed" because a local model was slow.

#: The conversation's size after a compaction, as a share of the window.
CHAT_TARGET_SHARE = 0.10
#: …and never more than this share of what the conversation was.
CHAT_TARGET_OF_CHAT = 0.40
#: Of that target, the share the summary may use; the rest is the verbatim tail.
SUMMARY_SHARE_OF_TARGET = 0.65
SUMMARY_MIN_TOKENS = 160
SUMMARY_CAP_TOKENS = 4000
#: A summary is never asked to be more than this share of what it replaces.
SUMMARY_OF_SOURCE = 0.5
#: Below this many conversation tokens a compaction cannot make it smaller.
COMPACT_MIN_CHAT_TOKENS = 240
#: The summariser's window when nothing proves it (the agent's own floor).
UNKNOWN_SUMMARIZER_WINDOW = 6000
#: What one tool result may put in front of the summariser when the whole does
#: not fit; tool output is the bulk of an agent chat and the least of its sense.
TOOL_RESULT_SOURCE_CHARS = 1200
#: How long one summary call may take: a local model reasons first.
SUMMARY_TIMEOUT_LOCAL = 180
SUMMARY_TIMEOUT_REMOTE = 90

#: The words the summary row starts with; `maybe_compact` counts them.
SUMMARY_ROW_PREFIX = "[Conversation summary"

CHAT_SUMMARY_SYSTEM_PROMPT = """You compact a conversation so it can continue in a much smaller context window. Everything you leave out is lost, so keep every fact that matters and drop only wording.

Write in this format:

### User Goal
What the user is trying to accomplish, in one or two sentences.

### Key Facts and Decisions
- Exact names, file paths, commands, URLs, numbers, versions, settings and identifiers — copied exactly.
- Decisions made and the user's stated preferences or constraints.
- Errors met and how they were resolved.

### What Was Done
- Completed actions and their results, in order.

### Current State and Next Steps
Where things stand at the end, what was last discussed, and what remains open.

Rules:
- If the transcript begins with an EARLIER SUMMARY, merge it in: keep every fact from it that still matters.
- Prefer terse bullet points to prose. No greetings, no commentary about summarizing.
- Stay under {budget} tokens."""


def _row_metadata(row) -> Dict[str, Any]:
    meta = row.get("metadata") if isinstance(row, dict) else getattr(row, "metadata", None)
    return meta if isinstance(meta, dict) else {}


def _row_role(row) -> str:
    role = row.get("role") if isinstance(row, dict) else getattr(row, "role", "")
    return str(role or "")


def _row_content(row) -> Any:
    return row.get("content") if isinstance(row, dict) else getattr(row, "content", None)


def _row_dict(row) -> Dict[str, Any]:
    if isinstance(row, dict):
        return row
    out = {"role": _row_role(row), "content": _row_content(row)}
    meta = _row_metadata(row)
    if meta:
        out["metadata"] = meta
    return out


def _row_reaches_the_model(row) -> bool:
    """`Session.get_context_messages`' rule: slash chatter and replies that
    never said a word are not sent."""
    from core.models import is_unanswered_reply
    if _row_metadata(row).get("source") == "slash":
        return False
    try:
        return not is_unanswered_reply(row)
    except Exception:
        return True


def _row_tokens(row) -> int:
    if not _row_reaches_the_model(row):
        return 0
    from src import model_context
    return int(model_context.estimate_tokens([_row_dict(row)]) or 0)


def is_compaction_summary(row) -> bool:
    meta = _row_metadata(row)
    return bool(meta.get("compacted")) and _row_role(row) == "system"


def is_compaction_marker(row) -> bool:
    meta = _row_metadata(row)
    return bool(meta.get("compacted")) and _row_role(row) != "system"


def plan_chat_compaction(history: List[Any], window: int) -> Dict[str, Any]:
    """Where to cut `history` for a compaction against `window` tokens.

    Returns `{"ok": True, "older": [...], "recent": [...], "summary_tokens": N,
    "chat_tokens": N, "target_tokens": N}` or `{"ok": False, "reason": ...}`
    with a sentence a person can read."""
    rows = list(history or [])
    costs = [_row_tokens(r) for r in rows]
    chat_tokens = sum(costs)
    if chat_tokens < COMPACT_MIN_CHAT_TOKENS:
        return {"ok": False, "reason": (
            f"This conversation is only about {chat_tokens} tokens, so compacting it "
            "would not make it any smaller.")}
    window = int(window or 0) or UNKNOWN_SUMMARIZER_WINDOW
    target = min(int(window * CHAT_TARGET_SHARE), int(chat_tokens * CHAT_TARGET_OF_CHAT))
    target = max(target, SUMMARY_MIN_TOKENS)
    summary_budget = max(SUMMARY_MIN_TOKENS, min(SUMMARY_CAP_TOKENS,
                                                 int(target * SUMMARY_SHARE_OF_TARGET)))
    tail_budget = max(0, target - summary_budget)

    # The newest messages that fit the tail, word for word, contiguous.
    cut = len(rows)
    spent = 0
    while cut > 0:
        cost = costs[cut - 1]
        if spent + cost > tail_budget:
            break
        spent += cost
        cut -= 1
    # A tool result never starts the tail without the call it answers, and the
    # last compaction's own rows are never "recent".
    while cut < len(rows) and (_row_role(rows[cut]) == "tool"
                               or is_compaction_summary(rows[cut])
                               or is_compaction_marker(rows[cut])):
        cut += 1
    older, recent = rows[:cut], rows[cut:]
    fresh = [r for r in older
             if not is_compaction_summary(r) and not is_compaction_marker(r)
             and _row_reaches_the_model(r) and _content_as_text(_row_content(r)).strip()]
    if not fresh:
        return {"ok": False, "reason": (
            "Nothing new to compact: everything before the last few messages is "
            "already summarized.")}
    older_tokens = sum(costs[:cut])
    summary_budget = max(SUMMARY_MIN_TOKENS // 2,
                         min(summary_budget, int(older_tokens * SUMMARY_OF_SOURCE)))
    return {"ok": True, "older": older, "recent": recent,
            "summary_tokens": summary_budget, "chat_tokens": chat_tokens,
            "target_tokens": target}


def _tool_call_lines(row) -> List[str]:
    calls = row.get("tool_calls") if isinstance(row, dict) else getattr(row, "tool_calls", None)
    out = []
    for tc in calls or []:
        fn = tc.get("function") if isinstance(tc, dict) else None
        if not isinstance(fn, dict):
            continue
        args = str(fn.get("arguments") or "")
        if len(args) > 400:
            args = args[:300] + " … " + args[-80:]
        out.append(f"(called {fn.get('name') or 'a tool'} {args})")
    return out


def _cap_text(text: str, cap: int) -> str:
    if cap <= 0 or len(text) <= cap:
        return text
    head = max(1, int(cap * 0.7))
    tail = max(0, cap - head)
    return text[:head].rstrip() + " […] " + (text[-tail:].lstrip() if tail else "")


def build_summary_source(older: List[Any], room_tokens: int) -> str:
    """The transcript the summariser reads: every older message in full when it
    fits `room_tokens`; otherwise tool results are cut first, then the longest
    messages, each keeping its beginning and end. An earlier summary is never
    cut — it is everything the chat already remembers."""
    entries = []   # [label, text, cappable]
    for row in older:
        if is_compaction_marker(row) or not _row_reaches_the_model(row):
            continue
        text = _content_as_text(_row_content(row)).strip()
        if is_compaction_summary(row):
            text = re.sub(r"^\[Conversation summary[^\]]*\]\s*", "", text)
            if text:
                entries.append(["EARLIER SUMMARY", text, False])
            continue
        role = _row_role(row) or "user"
        calls = _tool_call_lines(row)
        if calls:
            text = (text + "\n" if text else "") + "\n".join(calls)
        if not text:
            continue
        label = "TOOL RESULT" if role == "tool" else role.upper()
        entries.append([label, text, True])

    def total(items):
        return sum(len(label) + len(text) + 3 for label, text, _ in items)

    room_chars = max(2000, int(room_tokens / 0.3))
    if total(entries) > room_chars:
        for e in entries:
            if e[0] == "TOOL RESULT":
                e[1] = _cap_text(e[1], TOOL_RESULT_SOURCE_CHARS)
    if total(entries) > room_chars:
        fixed = sum(len(label) + 3 + (0 if cappable else len(text))
                    for label, text, cappable in entries)
        lengths = [len(text) for _l, text, cappable in entries if cappable]
        spare = max(0, room_chars - fixed)
        # The largest per-message cap whose total fits: binary search.
        lo, hi = 0, max(lengths or [0])
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if sum(min(n, mid) for n in lengths) <= spare:
                lo = mid
            else:
                hi = mid - 1
        cap = max(200, lo)
        for e in entries:
            if e[2]:
                e[1] = _cap_text(e[1], cap)
    return "\n\n".join(f"{label}: {text}" for label, text, _ in entries)


def condense_without_model(older: List[Any], budget_tokens: int) -> str:
    """The older messages condensed by Pantheon itself, for when no model wrote
    a summary: an earlier summary first (cut to half the room if it must be),
    then each message's opening, in order, sharing what is left."""
    room = max(400, int(budget_tokens / 0.3))
    parts: List[str] = []
    rows = []
    for row in older:
        if is_compaction_marker(row) or not _row_reaches_the_model(row):
            continue
        text = " ".join(_content_as_text(_row_content(row)).split())
        if not text:
            continue
        if is_compaction_summary(row):
            text = re.sub(r"^\[Conversation summary[^\]]*\]\s*", "", text)
            parts.append(_cap_text(text, room // 2))
            continue
        rows.append(((_row_role(row) or "user").capitalize(), text))
    left = max(0, room - sum(len(p) for p in parts))
    share = max(60, left // max(1, len(rows))) if rows else 0
    for role, text in rows:
        snippet = text if len(text) <= share else text[:share].rstrip() + " …"
        parts.append(f"- {role}: {snippet}")
    return "\n".join(parts)


_HARMONY_FINAL = re.compile(r"<\|channel\|>\s*final\s*<\|message\|>", re.IGNORECASE)
_THINK_BLOCK = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)


def clean_model_summary(text: str) -> str:
    """A summary as a model returned it, without what is not the summary: a
    harmony analysis channel left inline, a `<think>` block, the title."""
    text = text or ""
    found = list(_HARMONY_FINAL.finditer(text))
    if found:
        text = text[found[-1].end():]
    text = _THINK_BLOCK.sub("", text)
    text = re.sub(r"<\|[a-z_]+\|>", "", text)
    return normalize_compaction_summary(text)


def _fit_to_tokens(text: str, budget_tokens: int) -> str:
    """At most ~1.5× the budget, cut at a line, so a model that overran its
    word limit cannot undo the compaction."""
    limit = int(budget_tokens * 1.5 / 0.3)
    if len(text) <= limit:
        return text
    cut = text.rfind("\n", 0, limit)
    return text[: cut if cut > limit // 2 else limit].rstrip() + "\n…"


async def summarize_for_compaction(
    older: List[Any],
    summary_tokens: int,
    candidates: List[tuple],
) -> Dict[str, Any]:
    """Ask each `(url, model, headers)` in turn for the summary of `older`.

    Returns `{"summary": text, "by_model": model or None, "why_not": reason or
    None}`: `by_model` is None when no candidate answered and the text is
    `condense_without_model`'s."""
    from src import llm_core, model_context

    why_not = None
    seen = set()
    for url, model, headers in candidates:
        if not url or not model or (url, model) in seen:
            continue
        seen.add((url, model))
        try:
            ctx, known = await asyncio.to_thread(model_context.get_context_length_known, url, model)
        except Exception:
            ctx, known = 0, False
        window = int(ctx) if known and ctx else UNKNOWN_SUMMARIZER_WINDOW
        reasoning = llm_core._is_harmony_model(model)
        # Room for the reply: the summary, and for a model that reasons first,
        # its reasoning too.
        max_tokens = int(summary_tokens * 1.5) + (1024 if reasoning else 256)
        prompt = CHAT_SUMMARY_SYSTEM_PROMPT.replace("{budget}", str(summary_tokens))
        if reasoning:
            # gpt-oss reads its reasoning effort from the system message.
            prompt = "Reasoning: low\n\n" + prompt
        room = window - max_tokens - int(len(prompt) * 0.3) - 128
        source = build_summary_source(older, max(500, room))
        local = await asyncio.to_thread(model_context.is_local_endpoint, url)   # reads the endpoint table
        try:
            raw = await llm_core.llm_call_async(
                url, model,
                [{"role": "system", "content": prompt},
                 {"role": "user", "content": "Transcript to compact:\n\n" + source}],
                temperature=0.2, max_tokens=max_tokens, headers=headers,
                timeout=SUMMARY_TIMEOUT_LOCAL if local else SUMMARY_TIMEOUT_REMOTE,
                max_retries=1,
            )
        except Exception as e:
            why_not = getattr(e, "detail", None) or str(e) or type(e).__name__
            logger.warning("Compaction summary by %s failed: %s", model, why_not)
            continue
        summary = clean_model_summary(raw if isinstance(raw, str) else "")
        if not summary.strip():
            why_not = f"{model} returned no summary"
            logger.warning("Compaction summary by %s was empty", model)
            continue
        return {"summary": _fit_to_tokens(summary, summary_tokens),
                "by_model": model, "why_not": None}
    return {"summary": condense_without_model(older, summary_tokens),
            "by_model": None, "why_not": why_not or "no model is set up"}
