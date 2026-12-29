# SPDX-License-Identifier: AGPL-3.0-or-later
"""Opaque exact-action approvals with explicit task and chat scopes.

The server still seals and claims the first displayed action exactly once. The
selected scope then bypasses only the automatic post-external-context approval
gate for the rest of the resumed task or chat session. Browser-visible fields
are display copies, never authority.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any

from src.tool_approval_scopes import (
    CHAT_SESSION_APPROVAL_DECISION,
    DENY_APPROVAL_DECISION,
    ONCE_APPROVAL_DECISION,
    TASK_APPROVAL_DECISION,
    ToolApprovalScope,
    scope_for_decision,
)
from src.tool_capabilities import (
    CARRIED_TAINT_SOURCE,
    TAINT_KIND_CARRIED,
    TOOL_CLASSIFICATION_RECOGNISED,
    TOOL_CLASSIFICATION_UNAVAILABLE,
    ToolCapabilities,
    ToolGateDecision,
    capabilities_for_action,
    describe_effects,
    self_escalation_for,
)

logger = logging.getLogger(__name__)


DEFAULT_APPROVAL_TTL_SECONDS = 10 * 60
DEFAULT_MAX_PENDING_APPROVALS = 2048

# ── `P12-10` · a prompt nobody answered closes as denied ─────────────────────
#
# **What the code did before this row**, driven rather than assumed, because the
# row asserted a behaviour nobody had written down:
#
#   * Nothing blocks. `agent_loop` creates the pending approval, emits the card
#     and returns with `exit_code: None`. There is no caller on a future, so
#     "does it block, get a default, get an error, or silently proceed" has a
#     fourth answer: the asker has already gone, and what is left is a record
#     in this dict and a card in a transcript.
#   * The record was dropped LAZILY. `_purge_expired_locked` runs only from
#     `create`, `consume`, `peek` and `retire_for_session`; there is no sweeper.
#     Measured: past its deadline and before any other store call, the pending
#     was still in `_pending` and no event had been written.
#   * The first store call after the deadline wrote exactly one events row,
#     `kind=approval outcome=expired`, and decided nothing.
#   * An explicit `deny` recorded **nothing at all** and reported itself through
#     the out-parameter as `bad_decision` — the value reserved for a decision
#     the card never offered.
#
# So expiry was counted and denial did not exist. Now expiry IS the denial: one
# row, one verdict, and the surfaces that hold the card are told so they can
# mark it. (`B560` then gave the store a sweeper — `approval_sweep_loop`, below
# — so the denial arrives at the deadline on an idle box too, not at whatever
# store call came next.) `Law 10` — `denied_timeout` cannot be misread the way `expired`
# could, because `expired` is a statement about a clock and says nothing about
# what was decided.
APPROVAL_DENIED_TIMEOUT = "denied_timeout"
APPROVAL_DENIED = "denied"
APPROVAL_CLAIMED = "claimed"

APPROVAL_TIMEOUT_SETTING = "approval_timeout_seconds"
APPROVAL_TIMEOUT_ENV = "PANTHEON_APPROVAL_TIMEOUT_SECONDS"

# `FORBIDDEN.md` Part 2 keeps the approval store's TTL. Making it settable is
# not lifting it; the floor is what keeps that true. `0` is not "never
# expires" — an approval that never expires is the seal with an off switch, and
# somebody will type `0` meaning "off" exactly once. The ceiling is sanity
# rather than policy: a card nobody has looked at for a day is not waiting for
# an answer.
MIN_APPROVAL_TTL_SECONDS = 30
MAX_APPROVAL_TTL_SECONDS = 24 * 60 * 60


def resolve_approval_ttl_seconds(owner: Any = None) -> int:
    """The operator's approval deadline, resolved through `P12`'s four layers.

    Read per card rather than per process, so a change takes effect on the next
    approval and not on the next restart (`P12-03`).
    """
    from src.limit_policy import resolve_int_limit

    return resolve_int_limit(
        APPROVAL_TIMEOUT_SETTING,
        default=DEFAULT_APPROVAL_TTL_SECONDS,
        env_name=APPROVAL_TIMEOUT_ENV,
        owner=owner,
        minimum=MIN_APPROVAL_TTL_SECONDS,
        maximum=MAX_APPROVAL_TTL_SECONDS,
    ).value


# ── who is told when a card lapses ───────────────────────────────────────────
#
# The store knows an approval died; it does not know where the card that asked
# for it is drawn. A listener is how the denial leaves this module without this
# module reaching into `routes/` — `routes/chat_routes.py` registers one in
# `setup_chat_routes` that marks the persisted card `resolved: "deny"`, which is
# the same field an answered card gets and the field `chatRenderer` reads to
# stop drawing a live card on reload.
#
# Listeners are notified OUTSIDE the store lock. They write to the database, and
# holding the lock across that would serialise every approval in the process
# behind a disk write — and a listener that reached back into the store would
# deadlock outright.
_expiry_listeners: list[Any] = []
_expiry_listeners_lock = threading.Lock()


def register_approval_expiry_listener(listener) -> None:
    """Call *listener* with each `PendingToolApproval` that lapses.

    Idempotent: registering the same callable twice calls it once. Route setup
    runs more than once in the test suite, and a listener invoked twice would
    write the same denial twice.
    """
    with _expiry_listeners_lock:
        if listener not in _expiry_listeners:
            _expiry_listeners.append(listener)


def clear_approval_expiry_listeners() -> None:
    with _expiry_listeners_lock:
        _expiry_listeners.clear()


def approval_expiry_listeners() -> tuple:
    with _expiry_listeners_lock:
        return tuple(_expiry_listeners)


# ── who is told when a card is minted ────────────────────────────────────────
#
# `B1830`. The expiry listener's twin, for the other end of a card's life: Web
# Push (`src/web_push.py`) registers one so a card that waits on a person
# reaches their phone with the app closed. Same rules — idempotent, called
# outside the store lock, and a listener that raises changes nothing about the
# card. It is told the card exists; it decides nothing about it.
_created_listeners: list[Any] = []


def register_approval_created_listener(listener) -> None:
    with _expiry_listeners_lock:
        if listener not in _created_listeners:
            _created_listeners.append(listener)


def clear_approval_created_listeners() -> None:
    with _expiry_listeners_lock:
        _created_listeners.clear()


def approval_created_listeners() -> tuple:
    with _expiry_listeners_lock:
        return tuple(_created_listeners)


def _normalized_owner(owner: Any) -> str:
    return str(owner or "").strip().casefold()


def _normalized_workspace(workspace: Any) -> str:
    if not isinstance(workspace, str) or not workspace.strip():
        return ""
    return os.path.realpath(os.path.expanduser(workspace))


_MAX_APPROVAL_SELECTED_TOOLS = 512
_MAX_APPROVAL_TOOL_NAME_CHARS = 512
_MAX_APPROVAL_CONTINUATION_QUERY_CHARS = 4000


def _normalized_selected_tools(
    selected_tools: Any,
    *,
    required_tool: Any = None,
) -> tuple[str, ...]:
    if isinstance(selected_tools, str):
        selected_tools = (selected_tools,)
    try:
        values = selected_tools or ()
        names = {
            name.strip()
            for name in values
            if (
                isinstance(name, str)
                and name.strip()
                and len(name.strip()) <= _MAX_APPROVAL_TOOL_NAME_CHARS
            )
        }
        required_name = str(required_tool or "").strip()
        if required_name and len(required_name) <= _MAX_APPROVAL_TOOL_NAME_CHARS:
            names.add(required_name)
        ordered = sorted(names)
        if len(ordered) <= _MAX_APPROVAL_SELECTED_TOOLS:
            return tuple(ordered)
        kept = ordered[:_MAX_APPROVAL_SELECTED_TOOLS]
        if required_name and required_name in names and required_name not in kept:
            kept[-1] = required_name
            kept.sort()
        return tuple(kept)
    except TypeError:
        return ()


def _normalized_continuation_query(value: Any) -> str:
    # The query is server-derived from the interrupted run and already lives in
    # session history. Keep the pending copy bounded because approvals are held
    # in memory until consumed or expired.
    return str(value or "").strip()[:_MAX_APPROVAL_CONTINUATION_QUERY_CHARS]


def _canonical_digest(payload: dict[str, Any]) -> str:
    encoded = json.dumps(
        payload,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _coerced_round(value: Any) -> int:
    """`P4-11`. A round is a positive integer or nothing. Anything else — a
    string, a float, a negative — becomes 0, which the reader treats as
    "unknown" rather than showing a badge nobody can explain."""
    try:
        number = int(value)
    except (TypeError, ValueError):
        return 0
    return number if number > 0 else 0


def document_content_digest(content: Any) -> str:
    """Return the stable server-side fingerprint used to seal a document."""
    return hashlib.sha256(str(content or "").encode("utf-8")).hexdigest()


def _normalized_taint_trail(trail: Any, *, tainted: bool) -> tuple[dict[str, Any], ...]:
    """`P7-08`. A safe, complete copy of the trail for one card.

    Copied rather than referenced because the run that produced it keeps
    appending: a card is a statement about the moment it was minted, and a live
    list would rewrite that statement behind the person reading it.

    **Falls back rather than to nothing.** A producer that asserts taint without
    a trail — the teacher escalation asserts it directly, with no run context —
    still gets one entry saying the one true thing, so no card ever claims
    untrusted content influenced the run and then shows an empty list.
    """
    entries: list[dict[str, Any]] = []
    for entry in trail or ():
        if not isinstance(entry, dict):
            continue
        kind = str(entry.get("kind") or "").strip()
        source = str(entry.get("source") or "").strip()
        if kind and source:
            entries.append({"kind": kind, "source": source})
    if tainted and not entries:
        entries.append({"kind": TAINT_KIND_CARRIED, "source": CARRIED_TAINT_SOURCE})
    return tuple(entries)


def _binding_payload(
    *,
    owner: Any,
    session_id: Any,
    origin_run_id: Any,
    tool_name: Any,
    content: Any,
    workspace: Any,
    document_id: Any,
    document_version: Any,
    document_digest: Any,
    external_untrusted_context_seen: bool,
    selected_tools: Any,
    continuation_query: Any,
    effects: tuple[str, ...],
    result_integrity: str,
) -> dict[str, Any]:
    return {
        "owner": _normalized_owner(owner),
        "session_id": str(session_id or ""),
        "origin_run_id": str(origin_run_id or ""),
        "tool_name": str(tool_name or ""),
        "content": str(content or ""),
        "workspace": _normalized_workspace(workspace),
        "document_id": str(document_id or ""),
        "document_version": (
            int(document_version) if document_version is not None else None
        ),
        "document_digest": str(document_digest or "").strip().lower(),
        "external_untrusted_context_seen": bool(external_untrusted_context_seen),
        "selected_tools": list(
            _normalized_selected_tools(selected_tools, required_tool=tool_name)
        ),
        "continuation_query": _normalized_continuation_query(continuation_query),
        "effects": list(effects),
        "result_integrity": str(result_integrity),
    }


# `B1202` (`CHAT-U-11`, the UI/UX audit's § 5). The approval card's reason, in
# the person's words. The gate writes one sentence for two readers: the model,
# which reads it as the refusal (`tool_execution`: "Tool 'web_fetch' requires a
# separate user-authorized action because it can cause network_egress"), and
# the card, which drew it verbatim under its question. The card's question
# already names the action (*Let it reach the internet?*, `approvalTitle`) and
# its list names what the action can do, so the person is told only why they
# are being asked: *It has read outside data this turn, so this needs a yes
# from you.* The gate's sentence is untouched — the model and the run's log
# still read it — and a sentence the gate wrote for a reason of its own (a
# widening, a hire, a vault login) keeps its words, with the outside-data
# preamble said the same way. `tests/test_the_approval_card_speaks_plainly.py`
# drives the real gate's sentences through this, so a change to them shows.
_READ_OUTSIDE = "It has read outside data this turn"
_ASKS_EVERY_EFFECT = "This chat is set to ask before anything with an effect"
_GATE_PREAMBLES = (
    ("External untrusted context has already influenced this run. ", _READ_OUTSIDE),
    ("This conversation is set to confirm every effectful action. ", _ASKS_EVERY_EFFECT),
)
#: `B1670`. The gate's sentence ends with what in the call carries what tripped
#: it, when its arguments do — *(rm deletes files)*, *(write_file replaces
#: notes.md, which was there before this run began)*, the words a hire's card
#: uses (`tool_capabilities.call_reasons`) — and the card keeps them: a person
#: asked to approve a deletion is told it is one (`Law 15`).
_GATE_EFFECTS_TAIL = re.compile(
    r"Tool '[^']+' requires a separate user-authorized action because it can cause "
    r"[^.(]+?(?: \((?P<named>.+)\))?\.",
    re.S,
)


def card_summary(tool_name: str, content: str, owner: str | None = None, agent: str | None = None) -> dict | None:
    """`B2672`. A tool's own reading of a call for its card, or None. `owner`
    is whose map an `infra` plan is read against (`B2727`), `agent` who asks: what
    that one lacks and the person may give is on the card too (`B3040`)."""
    if tool_name not in ("host", "infra"):
        return None
    try:
        if tool_name == "infra":
            from src.agent_tools.infra_tools import card_summary as infra_summary
            return infra_summary(content, owner, agent)
        from src.agent_tools.hosts_tools import card_summary as host_summary
        return host_summary(content, owner)
    except Exception:  # noqa: BLE001 — the card still shows the sealed call
        logger.warning("a card's summary could not be read", exc_info=True)
        return None


def needs_access(pending: "PendingToolApproval") -> bool:
    """`B3040`. Whether a card still waits for the access it asks for."""
    from src.access_asks import missing
    return missing(pending.approval_id, pending.shown)


def access_ended(pending: "PendingToolApproval | None") -> None:
    """`B3040`. A card left without a yes: what was already given with it is taken back."""
    if pending is not None and isinstance(pending.shown, dict) and pending.shown.get("asks"):
        from src.access_asks import ended_without_a_yes
        ended_without_a_yes(pending.approval_id)


def card_words(reason: str) -> str:
    """The gate's sentence, as the approval card says it (`B1202`)."""
    text = (reason or "").strip()
    for gate_words, person_words in _GATE_PREAMBLES:
        if not text.startswith(gate_words):
            continue
        rest = text[len(gate_words):].strip()
        if not rest:
            return f"{person_words}, so this needs a yes from you."
        tail = _GATE_EFFECTS_TAIL.fullmatch(rest)
        if tail:
            named = f" ({tail['named']})" if tail["named"] else ""
            return f"{person_words}, so this needs a yes from you{named}."
        return f"{person_words}. {rest}"
    return text


@dataclass(frozen=True)
class PendingToolApproval:
    approval_id: str
    owner: str
    session_id: str
    origin_run_id: str
    tool_name: str
    content: str
    workspace: str
    document_id: str
    document_version: int | None
    document_digest: str
    external_untrusted_context_seen: bool
    effects: tuple[str, ...]
    result_integrity: str
    digest: str
    created_at: float
    expires_at: float
    # Server-only continuation state. Both fields are digest-bound and never
    # exposed in the browser payload.
    selected_tools: tuple[str, ...] = ()
    continuation_query: str = ""
    # `P4-11`. The agent round this action was requested in, so the card that
    # reports the approved run can carry the same number as the card the user
    # clicked approve on. Deliberately **outside** `_binding_payload` and so
    # outside the digest: it is a display integer with no bearing on what runs,
    # and widening the seal for a badge would mean changing the seal's meaning
    # for a cosmetic reason. Nothing reads it to make a decision.
    requested_round: int = 0
    # `P7-07` / `P7-08`. Why this card exists, as opposed to what it authorises.
    # **Deliberately outside `_binding_payload` and so outside the digest**, for
    # exactly the reason `requested_round` is: they are a rendering of a
    # decision the server has already taken, and `matches()` re-derives the
    # seal from the tool, the content and the capabilities alone. Widening the
    # seal to cover a sentence would change what the seal *means* — and a
    # replay whose run is tainted differently would then fail to match for a
    # display reason, which is the opposite of the property `FORBIDDEN.md`
    # Part 2 protects. Nothing reads any of the three to make a decision.
    tripped_effects: tuple[str, ...] = ()
    tool_classification: str = TOOL_CLASSIFICATION_RECOGNISED
    taint_trail: tuple[dict[str, Any], ...] = ()
    # `B967`. Where the action would run when it is not this machine
    # (`RUNS_IN_WORKSTATION`), so the card's phrases say "in your workstation"
    # rather than "on this machine". Outside `_binding_payload` for the same
    # reason as the three above: it is words about the action, not the action.
    # Where a call runs is decided at dispatch by the admin's routing switch,
    # and an approved `bash` command is the same command whichever box runs it;
    # sealing the words would make a replay fail to match for a display reason.
    runs_in: str = ""
    # `B1069`. What the interrupted turn had already gathered when it stopped
    # for this card — every message it added before the card, and the round
    # the card stopped, waiting for the approved call's result — so the
    # continuation asks the model again with all of it rather than with the
    # approved result alone. `agent_loop.PausedTurn`, built and read only
    # there; `None` from every producer with no turn to resume (the teacher
    # escalation, the skill tester, a card minted before this field).
    #
    # Outside `_binding_payload` and the digest, like `requested_round`: it
    # authorises nothing. The dispatcher runs the sealed tool and content and
    # nothing else, and the taint the transcript carries is already sealed as
    # `external_untrusted_context_seen` — every result in it that armed the
    # gate armed it before this card was minted, so the resumed run's gate
    # stands exactly where the interrupted one stood (`FORBIDDEN.md` Part 2).
    # Server-only, never in `public_payload`. In memory for the card's life
    # and no longer: one per chat (a new card supersedes it), dropped on
    # consume, expiry or the next ordinary message — it is what the run held.
    continuation_turn: Any = None
    # `B1103`. A workflow run's question (`P22-17`): the card belongs to the
    # run, which waits on it, and is answered from the run's own surfaces
    # (the notification, the waiting list, the Runs view — the workflow's
    # answer route), not from the chat it is bound to. So an ordinary message
    # typed into that chat does not withdraw it (`retire_for_session`) and a
    # newer card minted in that chat does not supersede it (`create`); it
    # still ends by its answer, its deadline, Stop or switch-off (the walker's
    # `_retire_cards`) and the store's size cap. Its taint is still carried
    # into that next chat turn — the security half of retiring a card stays.
    # Outside `_binding_payload` like the fields above: it decides the card's
    # life in this store, never what runs or who may answer.
    held_by_run: bool = False
    # `B2727`. An infrastructure plan's card as it was when it was made: names
    # resolved to things, addresses, machines and logins (`infra_plan.card`). The
    # chat, a notice and the Network page draw this one, and the run is held to
    # its `targets`, so a yes is for what was read. Server-made, never a caller's.
    shown: dict | None = None
    # `B3044`. Not empty when the card asks for a tool a switch of the person's keeps off:
    # every name the switches held then, so the run that goes on is held to the same.
    switched_off: frozenset = frozenset()
    # And what an earlier yes in the same answer switched on, so this card's yes goes on with it.
    switch_given: frozenset = frozenset()
    # No switch is off: the route left the tool out of this message, and the card says that.
    left_out: bool = False

    def default_reason(self) -> str:
        """`P4-04`. The card's own sentence when its producer wrote none.

        This was one fixed string asserting that untrusted context had
        influenced the run. Two of the three ways a card gets minted are not
        that: `P7-03`'s strict rungs mint cards in runs nothing ever tainted,
        and `B70`'s credential refusal is not about effects at all and no
        approval lifts it. On both, the fixed sentence sat directly above a
        `gate` block reading `tainted: false` — two contradicting statements on
        one surface, which is the ambiguity `Law 10` is about, on the one
        surface in this product where a person is being asked to consent.

        Derived from the payload's own state rather than passed in, so the
        sentence and the block beneath it cannot disagree. A producer that has
        a better sentence still passes one; every producer in the tree does,
        which is why this went unnoticed — an unreachable default is still a
        default, and the next producer gets whatever this says.
        """
        if self.tool_classification == TOOL_CLASSIFICATION_UNAVAILABLE:
            return (
                f"'{self.tool_name}' is not available to this session. "
                "Approving cannot make it available."
            )
        # `B1202`: in the person's words (`card_words`, above the class).
        if self.external_untrusted_context_seen:
            return f"{_READ_OUTSIDE}, so this needs a yes from you."
        return f"{_ASKS_EVERY_EFFECT}, so this needs a yes from you."

    def public_payload(self, *, reason: str | None = None) -> dict[str, Any]:
        payload = self._payload(reason=reason)
        summary = payload.get("summary")
        if summary:
            # `B2672`. A host fix is approved once, as a whole, and nothing
            # after it: "Approve" (or "Resolve all" for several steps) runs
            # exactly the listed commands; "Dismiss" runs none.
            payload["question"] = summary["title"]
            payload["options"] = [
                {"label": summary["approve_label"], "value": ONCE_APPROVAL_DECISION,
                 "description": "Run exactly these commands, in order, then the check. The next "
                                "fix asks again."},
                {"label": "Dismiss", "value": DENY_APPROVAL_DECISION,
                 "description": "Run none of them."},
            ]
        elif self.switched_off:
            question, says = self.switch_words()
            if self.tripped_effects:        # the gate would have asked too, and what it says still counts
                says = f"{says} {payload['description']}"
            payload.update(question=question, description=says, asks_for="switch", options=[
                {"label": "Allow", "value": ONCE_APPROVAL_DECISION, "description": says},
                {"label": "Not now", "value": DENY_APPROVAL_DECISION, "description": "It stays off, and this is not done."},
            ])
        return payload

    def switch_words(self) -> tuple[str, str]:
        """`B3044`. The question and the sentence under it, for a tool that is switched off."""
        from src.tool_policy import switch_of
        name, _ = switch_of(self.tool_name)
        if name and not self.left_out:
            return (f"{name} is off in this chat. Turn it on until this answer is done?",
                    f"It needs {name} for what is below. Your {name} switch stays as you set it, so the next message has it off again.")
        return (f"“{self.tool_name}” was left out of this message. Let this answer use it?",
                "It needs it for what is below. Your next message starts as usual.")

    def _payload(self, *, reason: str | None = None) -> dict[str, Any]:
        return {
            "kind": "tool_approval",
            "approval_id": self.approval_id,
            # The browser already owns this chat id. Persisting it with the
            # resolved card lets history-derived session grants remain bound to
            # this exact chat and prevents inheritance by a forked session.
            "session_id": self.session_id,
            "question": "Allow this task to continue?",
            # `P4-04`. The server's own written explanation of why this card
            # exists. It has been on the wire since exact approvals shipped and
            # `static/js/chatRenderer.js` has never read it — see the row. The
            # structured half of the same answer is `gate.tripped_effects`
            # below; these are two renderings of one decision and not two
            # decisions, which is why the fallback is derived rather than
            # written a second time.
            # `B1202`: in the person's words — `card_words` — while the gate's
            # own sentence stays what the model reads (`tool_execution`).
            "description": card_words(reason) if reason else self.default_reason(),
            "options": [
                {
                    "label": "Allow for this task",
                    "value": TASK_APPROVAL_DECISION,
                    "description": (
                        "Execute the sealed action and allow every otherwise-gated "
                        "action needed to finish this request. Current tool, account, "
                        "workspace, and sandbox restrictions still apply."
                    ),
                },
                {
                    # `P23-05` (C-NAMES, fx-chat's B1202): a chat is a chat; the
                    # value `approve` and its scope are untouched.
                    "label": "Allow for this chat",
                    "value": CHAT_SESSION_APPROVAL_DECISION,
                    "description": (
                        "Execute the sealed action and stop asking at this gate for "
                        "later requests in this chat. Current tool, account, workspace, "
                        "and sandbox restrictions still apply."
                    ),
                },
                {
                    "label": "Deny",
                    "value": DENY_APPROVAL_DECISION,
                    "description": "Do not execute the proposed action.",
                },
            ],
            # `B2672`. A tool whose call reads better as a card of its own (a
            # host fix: "Error detected on r430", the finding, each command
            # marked reversible or destructive, the check) says so here; the
            # sealed `content` below is still what is approved.
            "summary": self.shown or card_summary(self.tool_name, self.content, self.owner),
            "action": {
                "tool": self.tool_name,
                # Show the complete sealed input so approval never hides
                # trailing lines.  This is not read back as authority.
                "content": self.content,
                "digest": self.digest[:16],
                "effects": list(self.effects),
                "workspace": self.workspace or None,
                "document_id": self.document_id or None,
                "document_version": self.document_version,
            },
            # P7-06. Ranked, plain-language consequence, resolved here because
            # this payload is what *every* producer of an approval card hands to
            # the renderer — the chat loop, the compare pane, the background
            # monitor, the teacher escalation, and a card rebuilt from history.
            # Resolving it at each of those five instead would be five copies of
            # one answer, and refutation found three of them already disagreeing.
            #
            # It sits beside `action` rather than inside it because `action` is
            # the sealed input shown verbatim; this is a rendering of it. Safe to
            # add: `_canonical_digest` seals `_binding_payload`, a separate
            # server-side dict, and this view is never read back as authority.
            # `self.effects` stays alphabetical inside `action` for that reason —
            # it is the sealed value — while `effects` here is severity-ranked.
            # `B967`: in the words for where it runs; the values are the same.
            **describe_effects(self.effects, runs_in=self.runs_in or None),
            # `P4-21`. The ten-minute TTL was computed on every card and sent on
            # none, so the card stopped working with no warning and no
            # explanation — a button that silently becomes a 409. Absolute
            # rather than a remaining-seconds count, because a card can be
            # rebuilt from history minutes after it was made and a countdown
            # baked in at render time would start again from ten minutes.
            "expires_at": self.expires_at,
            "ttl_seconds": max(0, int(round(self.expires_at - self.created_at))),
            # `P7-07` / `P7-08`. Why the gate stopped *this* action, in one
            # block, beside the `effects` list that says what the tool can do in
            # general. The two are different questions and the card had only
            # ever been able to answer the second.
            #
            # Resolved here for the same reason `describe_effects` is: this
            # payload is what every producer of an approval card hands to a
            # renderer, and five copies of one answer is how three of them
            # ended up disagreeing (`P7-06`).
            #
            # `D-01` still defers *drawing* any of it. It is computed and sent.
            "gate": {
                # Severity-ranked, most severe first. Empty on a refusal that
                # was not about effects at all — see `tool_classification`.
                "tripped_effects": list(self.tripped_effects),
                "tripped_effect_labels": list(
                    describe_effects(self.tripped_effects, runs_in=self.runs_in or None)
                    .get("effect_labels", ())
                ),
                # `recognised` | `unrecognised` | `not_available`. An enum, not
                # a boolean (`Law 10`): `unrecognised` means the effects above
                # are this module's assumed worst case rather than a
                # measurement, and that is the case the row calls the risky one.
                "tool_classification": self.tool_classification,
                # What armed this run's gate, in the order it happened. Never
                # empty while `external_untrusted_context_seen` is true — a card
                # that says untrusted content influenced the run and then lists
                # nothing is two contradicting statements on one surface.
                "taint_trail": [dict(entry) for entry in self.taint_trail],
                "tainted": bool(self.external_untrusted_context_seen),
                # `B900`. The action widens the assistant's own reach (`P7-02`:
                # a switch turned on, a limit the person set raised). No allow
                # rule covers one — the store refuses `exact` for it and the
                # gate asks before every one whatever a `prefix` or `any` rule
                # says — so the card offers no "stop asking" chooser on it.
                # Derived from the sealed tool and content by the gate's own
                # question, never stored, never read back as authority.
                "widening": self_escalation_for(self.tool_name, self.content) is not None,
            },
        }


@dataclass
class ExactToolApproval:
    """A consumed exact first action plus an explicit continuation scope."""

    pending: PendingToolApproval
    scope: ToolApprovalScope = ToolApprovalScope.TASK
    # The seam consumed by agent_loop. Both chat-card allow choices cover the
    # complete resumed task, because one-action scope there immediately
    # re-entered the same gate on the next round. Callers with no resumable
    # chat still get SINGLE_ACTION, which leaves the gate armed behind the
    # sealed action.
    allow_remaining_actions: bool = True
    _claimed: bool = field(default=False, init=False, repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, init=False, repr=False)

    @property
    def grants_chat_session(self) -> bool:
        return self.scope is ToolApprovalScope.CHAT_SESSION

    def _matches_unlocked(
        self,
        *,
        owner: Any,
        session_id: Any,
        tool_name: Any,
        content: Any,
        workspace: Any,
        files: Any = None,
    ) -> bool:
        if self._claimed:
            return False
        # `B1660`: `files` is the claiming run's record of the files its turn
        # made (carried from the run that asked, on the card's paused turn),
        # so a rewrite of the run's own draft reads as it read when sealed.
        capabilities = capabilities_for_action(tool_name, content, files=files)
        effects = tuple(sorted(effect.value for effect in capabilities.effects))
        result_integrity = capabilities.result_integrity.value
        if (
            effects != self.pending.effects
            or result_integrity != self.pending.result_integrity
        ):
            return False
        expected = _binding_payload(
            owner=owner,
            session_id=session_id,
            origin_run_id=self.pending.origin_run_id,
            tool_name=tool_name,
            content=content,
            workspace=workspace,
            document_id=self.pending.document_id,
            document_version=self.pending.document_version,
            document_digest=self.pending.document_digest,
            external_untrusted_context_seen=(
                self.pending.external_untrusted_context_seen
            ),
            selected_tools=self.pending.selected_tools,
            continuation_query=self.pending.continuation_query,
            effects=effects,
            result_integrity=result_integrity,
        )
        return _canonical_digest(expected) == self.pending.digest

    def matches(
        self,
        *,
        owner: Any,
        session_id: Any,
        tool_name: Any,
        content: Any,
        workspace: Any,
        files: Any = None,
    ) -> bool:
        with self._lock:
            return self._matches_unlocked(
                owner=owner,
                session_id=session_id,
                tool_name=tool_name,
                content=content,
                workspace=workspace,
                files=files,
            )

    def claim(
        self,
        *,
        owner: Any,
        session_id: Any,
        tool_name: Any,
        content: Any,
        workspace: Any,
        files: Any = None,
    ) -> bool:
        with self._lock:
            if not self._matches_unlocked(
                owner=owner,
                session_id=session_id,
                tool_name=tool_name,
                content=content,
                workspace=workspace,
                files=files,
            ):
                return False
            self._claimed = True
            # P14-02 — approval outcomes. A claim is a human saying yes to a
            # specific tool on a specific payload; "how often is the ladder
            # asking, and does anyone answer" is not visible anywhere else.
            _record_approval(APPROVAL_CLAIMED, tool_name, owner, session_id)
            return True


def _record_approval(outcome: str, tool_name, owner, session_id) -> None:
    """P14-02 — approval outcomes. Guarded; approval logic never fails over
    instrumentation, because the failure mode there is a tool running that
    should not have."""
    try:
        from src.events import record_event
        record_event("approval", name=str(tool_name or "")[:200] or None,
                     owner=str(owner) if owner else None,
                     session_id=str(session_id) if session_id else None,
                     outcome=outcome)
    except Exception:
        pass


class ToolApprovalStore:
    """Thread-safe pending approval registry with destructive consumption."""

    def __init__(
        self,
        *,
        ttl_seconds: int | None = None,
        max_pending: int = DEFAULT_MAX_PENDING_APPROVALS,
    ):
        # `P12-10`. `None` means "ask the operator's setting on every card", so
        # a change to `approval_timeout_seconds` reaches the next approval
        # rather than the next restart — the module singleton below is built at
        # import and lives for the process.
        #
        # An explicit number is a caller saying *this one*, and a setting must
        # not move a deadline a caller chose on purpose. Scope, measured
        # 2026-09-18 over tracked `.py`: every `ttl_seconds=` call site is a
        # test (`test_the_approval_says_when_it_lapses`, `test_tool_approvals`,
        # `test_loop_instrumentation`, `test_an_unanswered_approval_closes_denied`).
        # No production caller pins one, so on a real install this is always the
        # resolved value.
        self._ttl_seconds = None if ttl_seconds is None else max(1, int(ttl_seconds))
        self._max_pending = max(1, int(max_pending))
        self._pending: dict[str, PendingToolApproval] = {}
        self._lock = threading.Lock()

    def ttl_seconds(self, owner: Any = None) -> int:
        """The deadline this store will stamp on the next card."""
        if self._ttl_seconds is not None:
            return self._ttl_seconds
        return resolve_approval_ttl_seconds(owner)

    def _card_ttl_seconds(self, owner: Any, asked: Any) -> int:
        """`create`'s `ttl_seconds`, clamped to the store's bounds; the
        store's own deadline when none (or no number) was asked for."""
        if asked is None or isinstance(asked, bool):
            return self.ttl_seconds(owner)
        try:
            value = int(asked)
        except (TypeError, ValueError, OverflowError):
            return self.ttl_seconds(owner)
        return max(MIN_APPROVAL_TTL_SECONDS, min(MAX_APPROVAL_TTL_SECONDS, value))

    def _purge_expired_locked(self, now: float) -> list[PendingToolApproval]:
        """Drop every lapsed approval and return them, for announcing.

        Returns rather than announces: the caller holds `self._lock`, and a
        listener writes to the database.
        """
        expired_ids = [
            approval_id
            for approval_id, pending in self._pending.items()
            if pending.expires_at <= now
        ]
        expired: list[PendingToolApproval] = []
        for approval_id in expired_ids:
            pending = self._pending.pop(approval_id, None)
            if pending is None:
                continue
            access_ended(pending)
            expired.append(pending)
            # P14-02 / `P12-10`. A question nobody answered is the outcome most
            # worth counting — a ladder that asks often and is answered rarely
            # is a ladder people have learned to ignore. It is recorded as a
            # DENIAL and not as a clock reading: the action did not run, and
            # `expired` was a word that left that unsaid.
            _record_approval(APPROVAL_DENIED_TIMEOUT,
                             getattr(pending, "tool_name", None),
                             getattr(pending, "owner", None),
                             getattr(pending, "session_id", None))
        return expired

    def _announce_expired(self, expired) -> None:
        """Tell every listener, outside the lock, never raising.

        Guarded for the same reason `_record_approval` is: approval logic must
        not fail over something downstream of the decision, because the failure
        mode there is a tool running that should not have.
        """
        if not expired:
            return
        for listener in approval_expiry_listeners():
            for pending in expired:
                try:
                    listener(pending)
                except Exception:  # pragma: no cover - defensive
                    logger.warning(
                        "approval expiry listener failed for %s",
                        getattr(pending, "approval_id", "?"),
                        exc_info=True,
                    )

    def create(
        self,
        *,
        owner: Any,
        session_id: Any,
        origin_run_id: Any,
        tool_name: Any,
        content: Any,
        workspace: Any,
        document_id: Any = None,
        document_version: Any = None,
        document_digest: Any = None,
        selected_tools: Any = None,
        continuation_query: Any = None,
        requested_round: Any = 0,
        external_untrusted_context_seen: bool,
        capabilities: ToolCapabilities,
        gate_decision: ToolGateDecision | None = None,
        taint_trail: Any = None,
        runs_in: Any = None,
        continuation_turn: Any = None,
        ttl_seconds: Any = None,
        held_by_run: bool = False,
        agent_id: Any = None,
        switched_off: Any = (),
        switch_given: Any = (),
        left_out: bool = False,
    ) -> PendingToolApproval:
        """`gate_decision` and `taint_trail` are display-only (`P7-07`,
        `P7-08`). Both default to nothing so the producers that have no run
        security context to hand — the teacher escalation, the skill tester —
        are untouched and keep minting exactly the card they minted before.
        `runs_in` (`B967`) is display-only in the same way and defaults the
        same way: the card says "on this machine" unless told otherwise.
        `continuation_turn` (`B1069`) is the interrupted turn's own record,
        outside the seal for the reason given on the field.

        `ttl_seconds` (`D-2026-10-02-01` §1): this card's deadline, when the
        caller has its own — a workflow step's question waits
        `workflow_approval_timeout_seconds` (12 h) while a chat card keeps
        the operator's `approval_timeout_seconds`. `None` (every existing
        caller) is the store's deadline, exactly as before. A number is clamped
        to `MIN_APPROVAL_TTL_SECONDS`…`MAX_APPROVAL_TTL_SECONDS`, the bounds
        the setting itself resolves within: the TTL is `FORBIDDEN.md` Part 2's,
        so no caller can name a card that never lapses (`0`) or one that waits
        a week. Anything that is not a number is the store's deadline."""
        now = time.time()
        effects = tuple(sorted(effect.value for effect in capabilities.effects))
        result_integrity = capabilities.result_integrity.value
        payload = _binding_payload(
            owner=owner,
            session_id=session_id,
            origin_run_id=origin_run_id,
            tool_name=tool_name,
            content=content,
            workspace=workspace,
            document_id=document_id,
            document_version=document_version,
            document_digest=document_digest,
            external_untrusted_context_seen=external_untrusted_context_seen,
            selected_tools=selected_tools,
            continuation_query=continuation_query,
            effects=effects,
            result_integrity=result_integrity,
        )
        pending = PendingToolApproval(
            approval_id=secrets.token_urlsafe(32),
            owner=payload["owner"],
            session_id=payload["session_id"],
            origin_run_id=payload["origin_run_id"],
            tool_name=payload["tool_name"],
            content=payload["content"],
            workspace=payload["workspace"],
            document_id=payload["document_id"],
            document_version=payload["document_version"],
            document_digest=payload["document_digest"],
            external_untrusted_context_seen=payload[
                "external_untrusted_context_seen"
            ],
            effects=effects,
            result_integrity=result_integrity,
            digest=_canonical_digest(payload),
            created_at=now,
            expires_at=now + self._card_ttl_seconds(owner, ttl_seconds),
            selected_tools=tuple(payload["selected_tools"]),
            continuation_query=payload["continuation_query"],
            requested_round=_coerced_round(requested_round),
            tripped_effects=tuple(
                getattr(gate_decision, "tripped_effects", ()) or ()
            ),
            tool_classification=str(
                getattr(gate_decision, "classification", None)
                or TOOL_CLASSIFICATION_RECOGNISED
            ),
            taint_trail=_normalized_taint_trail(
                taint_trail,
                tainted=payload["external_untrusted_context_seen"],
            ),
            runs_in=runs_in if isinstance(runs_in, str) else "",
            continuation_turn=continuation_turn,
            held_by_run=held_by_run is True,
            switched_off=frozenset(str(n) for n in switched_off or ()),
            switch_given=frozenset(str(n) for n in switch_given or ()),
            left_out=left_out is True,
            shown=card_summary(payload["tool_name"], payload["content"], payload["owner"], str(agent_id) if agent_id else None)
            if payload["tool_name"] in ("infra", "host") else None,
        )
        with self._lock:
            expired = self._purge_expired_locked(now)
            # The chat UI exposes one pending card per session, so supersede an
            # older action there. Headless/manual-test callers use an empty
            # session id; keep independent origin runs separate so two skill
            # tests owned by the same user cannot invalidate each other.
            superseded = [
                approval_id
                for approval_id, existing in self._pending.items()
                if (
                    existing.owner == pending.owner
                    and existing.session_id == pending.session_id
                    and (
                        bool(pending.session_id)
                        or existing.origin_run_id == pending.origin_run_id
                    )
                    # `B1103`: a workflow run's question is the run's.
                    and not existing.held_by_run
                )
            ]
            for approval_id in superseded:
                access_ended(self._pending.pop(approval_id, None))
            while len(self._pending) >= self._max_pending:
                oldest_id = min(
                    self._pending,
                    key=lambda approval_id: self._pending[approval_id].created_at,
                )
                access_ended(self._pending.pop(oldest_id, None))
            self._pending[pending.approval_id] = pending
        self._announce_expired(expired)
        for listener in approval_created_listeners():
            try:
                listener(pending)
            except Exception:  # pragma: no cover - defensive
                logger.warning("approval created listener failed for %s",
                               pending.approval_id, exc_info=True)
        return pending

    def pending_for(self, owner: Any, tool_name: str) -> list[PendingToolApproval]:
        """This person's live cards for one tool, oldest first: what the
        Network page draws before it runs (`B2727`). Decides nothing."""
        who, now = _normalized_owner(owner), time.time()
        with self._lock:
            return sorted((p for p in self._pending.values() if p.owner == who and p.tool_name == tool_name
                           and p.expires_at > now), key=lambda p: p.created_at)

    def consume(
        self,
        approval_id: Any,
        *,
        decision: Any,
        owner: Any,
        session_id: Any,
        allow_continuation: bool = True,
        outcome: dict[str, Any] | None = None,
    ) -> ExactToolApproval | None:
        """Consume a pending approval.

        ``allow_continuation`` is the caller's assertion that it owns a
        resumable conversation the granted scope can apply to. Callers without
        one (the skill tester, unattended audits) pass ``False`` and get the
        original one-use grant, so a button labelled "Allow once" cannot widen
        into a run-long bypass just because the chat card reuses the same wire
        value.

        `outcome`, when given, is filled in with `{"reason": ...}` saying which
        of the four ways this returned `None` happened (`P4-21`): `expired`,
        `unknown`, `not_yours`, `bad_decision`. It is an out-parameter so the
        four existing callers are untouched and the return type still says
        exactly what it said. Before it, a card that lapsed after ten minutes
        and a card belonging to somebody else produced the same `None` and the
        same "could not be consumed" — and only one of those is fixable by
        asking again.

        `expired` is reported **only to the owner of the pending action**, for
        the reason the ownership check below already exists: a bare id must not
        become an oracle for whether it was ever real.
        """
        now = time.time()
        expired: list[PendingToolApproval] = []
        try:
            with self._lock:
                approval_key = str(approval_id or "")
                # Read before the purge, so "it lapsed" can be told apart from
                # "it never existed" — the purge is what erased that difference.
                lapsed = self._pending.get(approval_key)
                expired = self._purge_expired_locked(now)
                pending = self._pending.get(approval_key)
                if pending is None:
                    if outcome is not None:
                        owned = (
                            lapsed is not None
                            and lapsed.owner == _normalized_owner(owner)
                            and lapsed.session_id == str(session_id or "")
                        )
                        outcome["reason"] = "expired" if owned else "unknown"
                    return None
                if (
                    pending.owner != _normalized_owner(owner)
                    or pending.session_id != str(session_id or "")
                ):
                    # Authentication is checked before destructive consumption
                    # so a leaked/guessed opaque id cannot be used to invalidate
                    # another owner's pending action.
                    if outcome is not None:
                        outcome["reason"] = "not_yours"
                    return None
                if scope_for_decision(str(decision or "").strip().lower()) is not None and needs_access(pending):
                    # `B3040`. Its card asks for more access and nobody gave it: not a yes
                    # yet, so the card stays as it is.
                    if outcome is not None:
                        outcome["reason"] = "needs_access"
                    return None
                self._pending.pop(approval_key, None)
            normalized_decision = str(decision or "").strip().lower()
            scope = scope_for_decision(normalized_decision)
            if scope is None:
                access_ended(pending)
                if outcome is not None:
                    # `P12-10`. A `deny` is one of the three decisions this card
                    # offers, and it reported itself as `bad_decision` — the
                    # value reserved for a decision the card never listed.
                    # `scope_for_decision` returns `None` for both because
                    # neither grants a continuation, which is a true statement
                    # about scope and was being read as one about validity.
                    outcome["reason"] = (
                        APPROVAL_DENIED
                        if normalized_decision == DENY_APPROVAL_DECISION
                        else "bad_decision"
                    )
                if normalized_decision == DENY_APPROVAL_DECISION:
                    # The other half of `P12-10`: a denial is recorded whoever
                    # made it. `src/task_scheduler.py` auto-denies every card a
                    # scheduled run produces, because no interactive surface can
                    # answer one, and not a single row said so.
                    _record_approval(APPROVAL_DENIED, pending.tool_name,
                                     pending.owner, pending.session_id)
                return None
            if not allow_continuation or scope is ToolApprovalScope.SINGLE_ACTION:
                return ExactToolApproval(
                    pending,
                    scope=ToolApprovalScope.SINGLE_ACTION,
                    allow_remaining_actions=False,
                )
            return ExactToolApproval(
                pending,
                scope=scope,
                allow_remaining_actions=True,
            )
        finally:
            self._announce_expired(expired)

    def peek(
        self,
        approval_id: Any,
        *,
        owner: Any = None,
        session_id: Any = None,
        outcome: dict[str, Any] | None = None,
    ) -> PendingToolApproval | None:
        """The pending action behind `approval_id`, or ``None``. Lapsed cards
        are purged first, as everywhere.

        `B561`. `outcome`, when given, says why it is ``None``, in `consume`'s
        words: ``expired`` when the card was here and lapsed **and** `owner`
        and `session_id` are the card's own (so an id is no oracle to anyone
        else), else ``unknown``. `POST /api/chat_stream` peeks before it
        consumes and answered every ``None`` with one neutral 409 — and since
        this purge removed the lapsed card, `consume`'s ``expired`` (the one
        reason that says *Ask again*) could never be reached from the chat.
        """
        now = time.time()
        approval_key = str(approval_id or "")
        with self._lock:
            # Read before the purge, as `consume` does: the purge is what
            # erases "it lapsed" from "it never existed".
            lapsed = self._pending.get(approval_key)
            expired = self._purge_expired_locked(now)
            found = self._pending.get(approval_key)
        self._announce_expired(expired)
        if found is None and outcome is not None:
            owned = (
                lapsed is not None
                and lapsed.owner == _normalized_owner(owner)
                and lapsed.session_id == str(session_id or "")
            )
            outcome["reason"] = "expired" if owned else "unknown"
        return found

    def sweep_expired(self, now: float | None = None) -> int:
        """`B560`. Deny and announce every lapsed card — and nothing else.

        `_purge_expired_locked` was reached only from `create`, `consume`,
        `peek` and `retire_for_session`, so on an idle box an unanswered card
        stayed pending past its deadline until somebody next touched the store:
        measured, no events row and no listener call until the first `peek`,
        which then produced all three at once, so the row's timestamp was the
        sweep and not the expiry. `approval_sweep_loop` calls this on a short
        period. Returns how many lapsed.
        """
        now = time.time() if now is None else now
        with self._lock:
            expired = self._purge_expired_locked(now)
        self._announce_expired(expired)
        return len(expired)

    def retire_for_session(self, *, owner: Any, session_id: Any, keep: bool = False) -> bool:
        """Discard pending actions superseded by an ordinary user turn.

        Returns whether any retired action carried external provenance, so the
        caller can preserve that security state without treating the new user
        message as an approval continuation.

        `B1103`. A card a workflow run holds (`held_by_run`) is not retired:
        it is the run's question, answered from the run, and the message was
        typed into the chat its step writes into. Its taint is still answered
        here, so the new turn carries it exactly as it would have.

        `B3010`. ``keep`` retires none, and answers their taint all the same:
        the turn was passed on from another chat, by a person who did not have
        these cards in front of them.
        """
        now = time.time()
        normalized_owner = _normalized_owner(owner)
        normalized_session = str(session_id or "")
        if not normalized_session:
            return False
        with self._lock:
            expired = self._purge_expired_locked(now)
            in_session = [
                approval_id
                for approval_id, pending in self._pending.items()
                if (
                    pending.owner == normalized_owner
                    and pending.session_id == normalized_session
                )
            ]
            carried_taint = any(
                self._pending[approval_id].external_untrusted_context_seen
                for approval_id in in_session
            )
            for approval_id in in_session:
                if not keep and not self._pending[approval_id].held_by_run:
                    access_ended(self._pending.pop(approval_id, None))
        self._announce_expired(expired)
        return carried_taint


tool_approval_store = ToolApprovalStore()


#: `B560`. How often lapsed approvals are swept when nothing else touches the
#: store. Against a deadline floor of `MIN_APPROVAL_TTL_SECONDS` (30 s), five
#: seconds keeps a denial within a sixth of the shortest card's life; a tick
#: with nothing lapsed is a dict scan under a lock. Jittered like every
#: recurring job (`P15-10`, `check-jitter.py`), though it reaches nothing off
#: this machine.
APPROVAL_SWEEP_SECONDS = 5.0


async def approval_sweep_loop(store: "ToolApprovalStore | None" = None, *,
                              period: float = APPROVAL_SWEEP_SECONDS) -> None:
    """`B560`. Sweep lapsed approvals for the life of the process.

    Started by `app.py` beside its other background loops. Runs on the event
    loop rather than a thread, because the expiry listener
    (`routes/chat_routes.deny_expired_tool_approval`) writes the session the
    same way an answered card does, and every other store call that announces
    an expiry runs there too.
    """
    from src.jitter import sleep_jittered

    target = store if store is not None else tool_approval_store
    while True:
        await sleep_jittered(period)
        try:
            target.sweep_expired()
        except Exception:
            # Never ends the loop: a missed sweep is caught by the next one, or
            # by the next store call, as before this row.
            logger.warning("Approval sweep failed; the next one will retry",
                           exc_info=True)
