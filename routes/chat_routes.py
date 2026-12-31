# SPDX-License-Identifier: AGPL-3.0-or-later
"""Chat routes — /api/chat, /api/chat_stream, /api/search."""

from src.owner_ids import RunsFor, owned as _owned  # `B2551`: account id first
import asyncio
from contextlib import nullcontext
import json
import os
import re
import time
import logging
from typing import Callable, Dict, Any, AsyncGenerator, List, Optional, Union

from fastapi import APIRouter, Request, HTTPException, Query, Depends
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, ValidationError

from core.models import ChatMessage, get_session_manager_instance
from src.request_models import ChatRequest
from src.llm_core import (
    _normalize_http_status,
    llm_call_async,
    llm_call_async_with_route_fallback,
    local_door_max_tokens,
    stream_llm,
    stream_llm_with_fallback,
)
from src.agent_loop import (
    memories_sent,
    pan_qwen_route_temperature,
    pending_steers, clear_steers,
    STEER_MAX_CHARS,
    stream_agent_loop,
    submit_steer,
)
from src import agent_runs
from src import reasoning_effort as _reasoning_effort
from src import message_reactions as _message_reactions   # `B1736`
from src import nobody_mode as _nobody   # `B2097`
from src import route_locality as _route_locality   # `B2400`
from src import chat_participants as _participants   # `B2562`
from src.apollo import passback as _passback   # `B3010`
from src.model_context import estimate_tokens
from src.context_compactor import (
    apply_compaction_state,
    compacted_frame,
    compaction_metric_figures,
    maybe_compact,
    trim_for_context,
    trim_left_out,
    trimmed_frame,
)
# `B921`: `P4-13`'s predicate moved to the compactor, so the agent loop's own
# `compacted` notice asks it too; imported under the name every caller here uses.
from src.context_compactor import shaping_shrank as _shaping_shrank
from src.chat_helpers import CHAT_GONE, coerce_message_and_session   # `B1216`
from src.endpoint_resolver import normalize_base as _normalize_base, build_chat_url
from src.foreground_model_routing import (
    build_foreground_model_candidates,
    build_foreground_route_descriptors,
    resolve_foreground_model_policy,
)
from src.session_search import search_session_messages, search_session_titles
from src.prompt_security import untrusted_context_message
from core.exceptions import SessionNotFoundError
from src.auth_helpers import (
    ONLY_A_PERSON_ANSWERS,
    effective_user,
    get_current_user,
    is_delegated_credential,
    request_is_a_person,
    require_api_token_scope,
    require_chat_api_token_scope,
    require_user,
    storage_owner_for_request,
)
from routes.session_routes import _verify_session_owner
from routes.document_helpers import _owner_session_filter
from core.database import SessionLocal, get_session_mode, set_session_mode
from core.database import Session as DBSession, ChatMessage as DBChatMessage
from core.database import Document as DBDocument, ModelEndpoint
from core.log_safety import redact_url
from routes.research_routes import _resolve_research_endpoint
from routes.model_routes import _visible_models
from src.env_flags import request_flag
from src.utc_clock import utcnow_naive  # `B2196`: not the deprecated datetime.utcnow()
def _mark_turn_start() -> None:
    """Start the turn clock (`P14-02`). Guarded: instrumentation must never be
    the reason a chat request fails to start."""
    try:
        from src.events import mark_turn_start
        mark_turn_start()
    except Exception:
        pass


from routes.chat_helpers import (
    approval_consume_message,
    escalation_grants_shell,
    escalation_withholds,
    note_escalation,
    resolve_session_auth,
    build_chat_context,
    save_assistant_response,
    run_post_response_tasks,
    count_turn_memories,
    needs_auto_name,
    auto_name_session,
    _spawn_bg,
    accumulate_token_usage,
    clean_thinking_for_save,
    shaping_stats,
    _allowed_models_for_request,
    _enforce_chat_privileges,
)
from src.action_intents import ToolIntent, classify_tool_intent as _classify_tool_intent
from src.image_model_ids import looks_like_image_generation_model
from src.tool_index import asks_for_the_browser
from src.tool_policy import (
    WEB_TOOL_NAMES,
    WITHHELD_BY_FEATURE,
    WITHHELD_BY_PLAN_MODE,
    WITHHELD_BY_POLICY,
    WITHHELD_BY_PRIVILEGE,
    SHELL_SWITCH,
    WITHHELD_BY_LEFT_OUT,
    WITHHELD_BY_SWITCH,
    RouteWithholds,
    build_effective_tool_policy,
    is_web_search_explicitly_denied,
    web_search_enabled_for_turn,
)
from src.tool_approvals import (
    register_approval_expiry_listener,
    tool_approval_store,
)
from src.tool_approval_scopes import (
    CHAT_SESSION_APPROVAL_DECISION,
    CHAT_SESSION_GRANT_REVOKED_FIELD,
    chat_session_grant_is_live,
    revoke_chat_session_grant,
    stamp_chat_session_grant,
)
from src.tool_security import delegated_credential_blocked_tools
from src import tool_allow_rules

logger = logging.getLogger(__name__)

# Track active streams for partial-save safety net
_active_streams: Dict[str, dict] = {}


class ToolAllowRuleCreate(BaseModel):
    """Body of `POST /api/tool-allow-rules` (P7-04)."""

    tool_name: str
    match_kind: str
    pattern: Optional[str] = ""
    # `B2328` (`code-ide` P8): what the rule does (allow, ask or deny) and the
    # project it holds in ("" — everywhere).
    effect: Optional[str] = "allow"
    project: Optional[str] = ""
    # Declared only so that a client which sends one is refused, rather than
    # having it silently rewritten to the caller. The stored owner always comes
    # from `_allow_rule_owner`.
    owner: Optional[str] = None


def _allow_rule_owner(request: Request) -> str:
    """The owner an allow-rule request may read and write, or a refusal.

    `require_user` first: it 403s a bearer API token — no token scope grants the
    right to lower an owner's confirmation gate — and 401s an unauthenticated
    caller. `storage_owner_for_request` then resolves the explicit no-login mode
    to the reserved local owner instead of the legacy NULL bucket, because a
    rule with no owner is a rule that matches for everybody.
    """
    require_user(request)
    owner = storage_owner_for_request(request)
    if not owner:
        raise HTTPException(403, "Allow rules need a signed-in owner")
    return owner

# How a refused steer answers on the wire. None of these may be 404, 405 or
# 501: `chatStream.js` reads exactly those three as "this build has no steer
# transport", hides the control and stops asking for the rest of the page's
# life — so a refusal that borrowed one would retire a working feature. The
# same rule binds the ownership refusal, which is why `chat_steer` re-stamps
# `_verify_session_owner`'s 404 as 403 instead of letting it through.
# The next-step suggestion's ceiling, reasoning included (`/api/chat/next-step`).
NEXT_STEP_MAX_TOKENS = 320

_STEER_REFUSAL_STATUS = {
    "no_active_run": 409,   # the session is the caller's; the run is over
    "too_many": 429,        # STEER_MAX_PENDING, counted in agent_loop
    "too_long": 400,        # STEER_MAX_CHARS, likewise
    "empty": 400,
}


def _coding_agent(surface, name) -> tuple:
    """`(name, job)` of whom a chat's words are said to: the agent named, or
    the Code window's own when none was picked there."""
    if name or surface != "code":
        return str(name or ""), ""
    return "the coding agent", "reads, writes and changes the code of the project open in the Code window"


def _door_off_the_loop(request, owner, words, *, surface="", name="", **kw):
    """`B3010`. `passback.at_the_door` for a message typed in a chat, read off
    the event loop. None for a person whose Apollo is switched off."""
    from src.tool_privileges import refuse_unless
    try:
        refuse_unless(request, "can_use_assistant")
    except HTTPException:
        return None
    name, job = _coding_agent(surface, name)
    db = SessionLocal()
    try:
        return _passback.at_the_door(db, owner, words, name=name, job=job, **kw)
    except Exception:  # noqa: BLE001 — help, never a gate: the agent has it
        logger.warning("A message to an agent was not looked at for Apollo", exc_info=True)
        return None
    finally:
        db.close()


def _stream_is_steerable(
    *,
    chat_mode: str,
    is_image_session: Union[bool, Callable[[], bool]],
    do_research: bool,
    compare_mode: bool = False,
) -> bool:
    """Whether a steer sent during this stream can actually reach the model.

    `stream_with_save` picks one of three destinations, and only the last of
    them drains the steer inbox (`consume_steers_for_round` and `clear_steers`
    exist nowhere else): an image-generation session generates and returns;
    ``chat_mode == "chat"`` goes to `stream_llm_with_fallback`; everything else
    runs the agent loop. Research is refused here even though it can end up on
    the agent branch: a research turn that actually researches returns from its
    own block before the three-way choice is made, and the one case that falls
    through (the clarifying-questions round) is not worth mirroring an inner
    `_skip_research` decision to catch. The cost of this conservatism is a
    steer that is queued instead of applied; the cost of the opposite error is
    the user's words accepted into an inbox nothing reads.

    ``compare_mode`` is a fourth refusal and a different KIND of one: a compare
    pane's stream is fine in itself, but it is returned raw and never reaches
    `agent_runs.start`, so `is_steerable` — which reads the registry — answers
    False for it no matter what this returns. It was previously outside the
    predicate because the only caller ran after compare mode had returned.
    `B14` gave the predicate a second reader, the `stream_steerable` event,
    which IS emitted on a compare pane; leaving the clause at one call site
    would have made the announcement the one inaccurate thing this produces.

    ``is_image_session`` accepts a thunk because it is the only expensive term:
    `_is_image_generation_session` opens a DB session and queries the endpoint
    table, while the other three are locals. The route cannot hand over the
    answer it already has — `image_generation_session` in `chat_stream` is computed
    BEFORE `build_chat_context` normalises the session's model, and this
    predicate's question is about the normalised one — so the choice is a second
    query or a deferred one. Deferred: a chat turn, a research turn and a compare
    pane are all settled by terms that are already in registers. Bools still
    work, and the table test passes them.

    Kept as one named predicate rather than an expression at the call sites so
    the four conditions are stated once, next to the reason for each.
    """
    if chat_mode == "chat" or do_research or compare_mode:
        return False
    return not (is_image_session() if callable(is_image_session) else is_image_session)


def _stream_failure_status(chunk: str) -> Optional[int]:
    """Extract a provider status without retaining provider-supplied detail."""

    try:
        for line in str(chunk or "").splitlines():
            if not line.startswith("data: "):
                continue
            status = json.loads(line[6:]).get("status")
            return _normalize_http_status(status)
    except json.JSONDecodeError:
        return None
    return None


def _reject_delegated_tool_approval(request: Request) -> None:
    """Refuse an approval answered by a bearer API token.

    `B70`. A tool approval records that a **human** authorized one dangerous
    action. A token is a delegated credential handed to an integration, so when
    it answers the prompt it triggered, nobody is asked and the gate collapses
    into an extra round trip. Owner and session already match here — the token
    is answering on behalf of the account that minted it — which is exactly why
    nothing else would have caught this.

    `B1926`. The agent's own loopback (`app_api`, with the internal-tool token
    and `X-Pantheon-Owner`) is named the owner too, so a run could answer
    another chat's card, and an *Allow for this chat* minted a chat-wide grant
    nobody gave. Only a person answers (`request_is_a_person`, `B1005`).
    """
    if is_delegated_credential(request):
        raise HTTPException(
            403,
            "Tool approvals require an interactive session. "
            "API tokens cannot authorize a gated action.",
        )
    if not request_is_a_person(request):
        raise HTTPException(403, ONLY_A_PERSON_ANSWERS)


def _thinking_record(thinking_response: str, round_thinking: Optional[list] = None) -> dict:
    """`P23-04` (CHAT-M-21, CHAT-M-16). What a reply keeps of its reasoning.

    Each agent round's reasoning, in order (``round_thinking``), so a reload
    draws a thinking block per round as the live stream did; and the whole as
    one string (``thinking``), the rounds joined by a blank line. Measured on
    `9560d50`: the rounds were concatenated with no separator ("…the rows.Reminders:
    41 agree…") and a reload drew none of it. A reply with no rounds (Chat
    mode) keeps the one string, as before. Empty when there was no reasoning.
    """
    rounds = [str(t or "").strip() for t in (round_thinking or [])]
    if any(rounds):
        return {"thinking": "\n\n".join(t for t in rounds if t), "round_thinking": rounds}
    whole = str(thinking_response or "").strip()
    return {"thinking": whole} if whole else {}


def _shown_tool_row(event: Any, approval_digest: str = "") -> Optional[dict]:
    """`B1247` (fx2-chat). A tool row the browser was shown, kept the way the
    loop keeps it for a finished reply, so a reply the person stopped reloads
    with its rows and as one reply.

    Measured on the showcase (`1049a26`): Stop in the middle of an agent turn
    saved the reply's text and reasoning and none of its rows, so the reload
    drew a plain message — the rows gone, the steps' reasoning in one block,
    and (after an approval) a second reply under the one that paused. A
    ``tool_output`` is a call that ran: kept without its frame ``type`` and the
    document body a writing card streams. A ``tool_blocked`` is a call that was
    refused, kept as the loop keeps a refusal (`P4-20`: ``blocked``, its reason
    as the output). The call an approval let through carries that approval's
    fingerprint, as the loop's own record of it does (``approval_digest``), so
    the reload puts it in place of the row that asked. ``None`` for anything else.
    """
    if not isinstance(event, dict):
        return None
    kind = event.get("type")
    if kind == "tool_output":
        row = {k: v for k, v in event.items() if k not in ("type", "document_content")}
        if row.get("approved") and approval_digest:
            row["approval_digest"] = approval_digest
        return row
    if kind == "tool_blocked":
        row = {k: v for k, v in event.items() if k not in ("type", "reason")}
        row.update({"output": str(event.get("reason") or ""), "exit_code": None, "blocked": True})
        return row
    return None


def _approval_fingerprint(exact_approval: Any) -> str:
    """`B1247`. The fingerprint the loop gives the call an approval let
    through (`approval_digest`, ``exact_approval.pending.digest[:16]`` in
    `src/agent_loop.py`) — the one its row is matched to the row that asked by.
    ``''`` when this run continues no approval."""
    pending = getattr(exact_approval, "pending", None)
    return str(getattr(pending, "digest", "") or "")[:16]


def _mark_tool_approval_resolved(sess, approval_id: Any, decision: Any) -> bool:
    """Persist a consumed approval decision on its existing tool event."""

    approval_key = str(approval_id or "")
    normalized_decision = str(decision or "").strip().lower()
    if not approval_key or normalized_decision not in {"approve", "approve_task", "approve_once", "deny"}:
        return False

    message_id = None
    resolved_metadata = None
    for item in reversed(getattr(sess, "history", []) or []):
        metadata = getattr(item, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        tool_events = metadata.get("tool_events")
        if not isinstance(tool_events, list):
            continue
        for event in reversed(tool_events):
            ask_user = event.get("ask_user") if isinstance(event, dict) else None
            if not isinstance(ask_user, dict):
                continue
            if str(ask_user.get("approval_id") or "") != approval_key:
                continue
            ask_user["resolved"] = normalized_decision
            # B70. The signature is written only here, on the server's own
            # resolve path, so a card edited into a transcript never carries
            # one. `stamp_chat_session_grant` also *removes* a stale signature
            # when the decision is not a chat-session grant, so downgrading a
            # `deny` to an `approve` in the transcript does not resurrect one.
            stamp_chat_session_grant(
                ask_user,
                getattr(sess, "id", ""),
                normalized_decision,
            )
            message_id = metadata.get("_db_id")
            resolved_metadata = {
                key: value for key, value in metadata.items() if key != "_db_id"
            }
            break
        if resolved_metadata is not None:
            break

    if resolved_metadata is None or not message_id:
        return False

    return _persist_message_metadata(
        str(getattr(sess, "id", "")), message_id, resolved_metadata
    )


def _persist_message_metadata(session_id: str, message_id: Any, metadata: dict) -> bool:
    """Write one message's metadata back to the row it came from.

    Split out of `_mark_tool_approval_resolved` by `P7-09`, which needed the
    same write for a different edit and would otherwise have been a second copy
    of the `_db_id` convention, the owner filter and the rollback (`Law 14`).
    """
    if not message_id:
        return False
    payload = {key: value for key, value in metadata.items() if key != "_db_id"}
    from core.label_stores import session_db   # `B2427`
    db = session_db(str(session_id or ""), SessionLocal)
    try:
        db_message = db.query(DBChatMessage).filter(
            DBChatMessage.id == message_id,
            DBChatMessage.session_id == str(session_id or ""),
        ).first()
        if db_message is None:
            return False
        db_message.meta_data = json.dumps(payload)
        db.commit()
        return True
    except Exception:
        db.rollback()
        logger.exception("Failed to persist chat message metadata")
        return False
    finally:
        db.close()


def _add_late_notes(sess, session_id: str, message_id: Any, notes: list) -> bool:
    """`B1031`. Notes a turn drew after its reply was saved at its terminal —
    a teacher whose own model failed ends in `agent_terminal`, which saves the
    reply, and `run_teacher_inline` may then send `escalation_failed` — written
    onto that reply, in memory and on its row (`_persist_message_metadata`, as
    update-last-meta writes a late figure), rather than saved as a second reply
    by the `[DONE]` that follows, or lost."""
    if not message_id:
        return False
    for item in reversed(getattr(sess, "history", None) or []):
        metadata = getattr(item, "metadata", None)
        if isinstance(metadata, dict) and metadata.get("_db_id") == message_id:
            if notes:
                metadata["agent_notes"] = list(notes)
            else:
                metadata.pop("agent_notes", None)
            return _persist_message_metadata(session_id, message_id, metadata)
    return False


async def _what_the_stop_saved(session_manager, session_id: str, run, *,
                               wait_s: float = 3.0) -> Optional[Dict[str, Any]]:
    """`B1205` (fx-chat). The reply a stopped run saved, as ``{"id", "content"}``,
    or ``None``.

    A Stop cancels the detached run, and the run saves what it had streamed —
    including the delta that was in flight when the Stop landed, which the
    browser, its reader already cut, never drew: Escape at *Here is a* left the
    bubble saying that and the record saying *Here is a long*, so a reload
    showed a word more than the screen had. The cancellation is waited for
    (briefly — the save is the first thing the run does with it) and the reply
    it marked ``stopped`` is read back; the browser redraws the bubble from it.
    A run that saved nothing, or not yet, answers ``None`` and the bubble keeps
    what it drew.
    """
    task = getattr(run, "task", None)
    if task is not None and not task.done():
        try:
            await asyncio.wait({task}, timeout=wait_s)
        except Exception:
            return None
    try:
        sess = session_manager.get_session(session_id)
    except KeyError:
        return None
    from routes.history.history_routes import _stoppable_reply
    msg = _stoppable_reply(getattr(sess, "history", None) or [])
    meta = getattr(msg, "metadata", None) if msg is not None else None
    content = getattr(msg, "content", None)
    if not isinstance(meta, dict) or not meta.get("stopped") or not isinstance(content, str):
        return None
    return {"id": meta.get("_db_id"), "content": content}


def _iter_session_approval_cards(sess):
    """Every approval card in a transcript, oldest first, with its message.

    Yields `(metadata, ask_user)`. One walker so the grant listing and the
    revoke path cannot disagree about where grants live — `P7-09` is a row about
    a control that was unlistable *and* unrevokable, and giving each half its
    own traversal is how the two would drift.
    """
    for item in getattr(sess, "history", []) or []:
        metadata = getattr(item, "metadata", None)
        if not isinstance(metadata, dict):
            continue
        tool_events = metadata.get("tool_events")
        if not isinstance(tool_events, list):
            continue
        for event in tool_events:
            ask_user = event.get("ask_user") if isinstance(event, dict) else None
            if isinstance(ask_user, dict):
                yield metadata, ask_user


def list_chat_session_grants(sess) -> List[Dict[str, Any]]:
    """`P7-09`. Every session-wide grant this chat has ever handed out.

    Revoked ones are listed too, and that is the point rather than an oversight:
    a page that shows only live grants cannot tell "you never gave one" apart
    from "you gave one and took it back", and the second is the state a person
    checking after a revoke is in.
    """
    session_id = str(getattr(sess, "id", "") or "")
    grants: List[Dict[str, Any]] = []
    for _metadata, ask_user in _iter_session_approval_cards(sess):
        if ask_user.get("kind") != "tool_approval":
            continue
        if ask_user.get("resolved") != CHAT_SESSION_APPROVAL_DECISION:
            continue
        if str(ask_user.get("session_id") or "") != session_id:
            continue
        action = ask_user.get("action") if isinstance(ask_user.get("action"), dict) else {}
        grants.append({
            "approval_id": ask_user.get("approval_id"),
            "tool": action.get("tool"),
            "digest": action.get("digest"),
            # `Law 10`: an enum, not `live: true/false`. `revoked` and `stale`
            # are different states — the second is a grant whose signature no
            # longer verifies for some reason other than a revoke (a rotated
            # application key, a transcript copied between installs) and it is
            # not something a person did.
            "state": (
                "revoked"
                if ask_user.get(CHAT_SESSION_GRANT_REVOKED_FIELD)
                else (
                    "live"
                    if chat_session_grant_is_live(ask_user, session_id)
                    else "stale"
                )
            ),
        })
    return grants


def revoke_chat_session_grants(sess) -> int:
    """`P7-09`. Take back every live session-wide grant in this chat.

    Returns how many were taken back. **The gate re-arms on the next turn with
    no further work**, because the grant was never stored: `get_context_messages`
    re-derives it from the transcript every time, and the signature this removes
    is the only thing that derivation accepts (`B70`).

    A message whose metadata cannot be written back is counted as NOT revoked,
    because an in-memory revoke that does not survive the next session load is
    the failure `P7-04`'s own revoke path names out loud: telling somebody a
    grant is gone when it is not is worse than telling them it could not be.
    """
    session_id = str(getattr(sess, "id", "") or "")
    touched: dict[Any, tuple[dict, int]] = {}
    for metadata, ask_user in _iter_session_approval_cards(sess):
        if not chat_session_grant_is_live(ask_user, session_id):
            continue
        if revoke_chat_session_grant(ask_user):
            existing, count = touched.get(id(metadata), (metadata, 0))
            touched[id(metadata)] = (existing, count + 1)
    revoked = 0
    for metadata, count in touched.values():
        # Count only what survives a reload. The in-memory edit stands for this
        # process either way, which is the safe direction to fail in.
        if _persist_message_metadata(session_id, metadata.get("_db_id"), metadata):
            revoked += count
    return revoked


def deny_expired_tool_approval(pending) -> bool:
    """`P12-10`. Mark a lapsed card denied in the transcript that asked for it.

    The run that asked has already returned — it emitted the card and ended —
    so the only thing left holding the question is the persisted tool event
    the browser rebuilds the card from. Before this row nothing ever wrote
    `resolved` on it for a lapse, so a reloaded chat drew the card as live
    (`chatRenderer.renderAskUserCard` returns `null` only when `resolved` is
    set) and its buttons answered 409 on the click.

    This is the same field and the same writer an answered card uses, so there
    is one way a card becomes resolved and not two (`Law 14`). Returns whether
    the denial was written; `False` covers the ordinary cases — no session
    manager in this process (a CLI, a test), a session nobody has loaded, a
    card from a surface with no transcript.
    """
    manager = get_session_manager_instance()
    if manager is None:
        return False
    session_id = str(getattr(pending, "session_id", "") or "")
    approval_id = str(getattr(pending, "approval_id", "") or "")
    if not session_id or not approval_id:
        return False
    sess = (getattr(manager, "sessions", None) or {}).get(session_id)
    if sess is None:
        try:
            sess = manager.get_session(session_id)
        except Exception:
            return False
    if sess is None:
        return False
    try:
        return _mark_tool_approval_resolved(sess, approval_id, "deny")
    except Exception:
        logger.warning(
            "Could not mark lapsed tool approval %s denied", approval_id,
            exc_info=True,
        )
        return False


async def _tool_approval_resolution_stream(decision: str) -> AsyncGenerator[str, None]:
    yield f"data: {json.dumps({'type': 'tool_approval_resolved', 'decision': decision})}\n\n"
    yield "data: [DONE]\n\n"


def _chat_candidate_request_factory(
    messages,
    fallback_context_length: int = 0,
    *,
    session=None,
    owner: Optional[str] = None,
    temperature=None,
    explicit_params=frozenset(),
    max_tokens=None,
    heard=None,
    transcribe=None,
):
    """Shape one route-neutral Chat prompt for each candidate window.

    `B1566`. Given the turn's *heard* recordings (the attachment records whose
    card said the selected model was given the recording itself) and a
    *transcribe* coroutine (`{id: transcript}` for a list of ids), a candidate
    that does not hear is sent each one as its transcript or the not-heard
    sentence (`document_processor.unheard_turn`), asked for once and only when
    such a candidate is tried; ``state["unheard"][index]`` is what that
    candidate's card says, which the route shows if it is the one that answers.

    `B935`. Given the turn's *temperature*, each candidate also gets its own:
    ``pan_qwen_route_temperature`` holds a ``pantheon-qwen3`` candidate at the
    finetune's 0.2 unless the person chose the number (*explicit_params*), and
    leaves every other candidate at the caller's value — the per-candidate rule
    the agent loop already uses, so a mixed fallback chain leaks the cap in
    neither direction on these doors either. ``None`` asks for nothing and the
    request keeps its old shape.

    `B934`. Given the turn's *max_tokens* (the preset's), each candidate gets
    ``local_door_max_tokens`` for its own URL: the ceiling a person typed for
    local inference, on a local candidate, and the preset's number on anything
    else — so a cloud fallback is never sent a local machine's number. With no
    ceiling typed it is the preset's number for every candidate, as before.

    `B1029`'s resend (`B1087`) is not this factory's: both doors pass
    the preset's own number as ``max_tokens_floor`` beside the call, and the
    fallback wrappers merge it into every candidate's kwargs — one number, the
    same for every candidate, so it is not set here a second time.
    """

    state = {
        "requests": {},
        "context_lengths": {},
        "trim_stats": {},
        "compaction_stats": {},
        "compactions": {},
        "was_compacted": {},
    }

    async def factory(index, candidate_url, candidate_model, candidate_headers):
        compaction_state = {}
        candidate_messages, context_length, was_compacted = await maybe_compact(
            session,
            candidate_url,
            candidate_model,
            list(messages),
            candidate_headers,
            owner=owner,
            persist=False,
            compaction_state=compaction_state,
        )
        if not context_length:
            context_length = fallback_context_length
        request_messages = trim_for_context(candidate_messages, context_length)
        # `B1572`. Read before a recording is put into words below, which
        # rewrites the person's message as a new object.
        left_out = trim_left_out(candidate_messages, request_messages)
        # `B1650`. And the saved memories it left out, which the turn then
        # does not name as used if this candidate is the one that answers.
        from src.agent_loop import _saved_memory_facts, memories_not_sent
        memories_left_out = memories_not_sent(
            _saved_memory_facts(candidate_messages), _saved_memory_facts(request_messages))
        # `B1290`. Only the selected model was asked whether it hears; a
        # fallback that says nothing, or no, is sent the turn's words alone —
        # an audio part it does not take would fail the turn it is rescuing.
        from src.attachment_refs import has_sounds
        if has_sounds(request_messages):
            from src.chat_helpers import audio_answer
            if await asyncio.to_thread(audio_answer, candidate_model or "",
                                       candidate_url or "") is not True:
                # `B1566`: and each recording in words, not "given as sound".
                from src.document_processor import unheard_turn
                if heard and "transcripts" not in state:
                    try:
                        state["transcripts"] = (
                            await transcribe([r.get("id") for r in heard]) if transcribe else {})
                    except Exception:
                        logger.warning("B1566: transcribing for a fallback failed", exc_info=True)
                        state["transcripts"] = {}
                request_messages, words = unheard_turn(
                    request_messages, heard or [], state.get("transcripts"), owner=owner)
                if words:
                    state.setdefault("unheard", {})[index] = words
        state["requests"][index] = request_messages
        state["context_lengths"][index] = context_length
        state["compactions"][index] = compaction_state
        state["was_compacted"][index] = was_compacted
        # `P4-13`. The trim's "before" is the list that went INTO the trim —
        # `candidate_messages`, after compaction — not the list this factory was
        # handed. It used to be the latter, so `context_messages_before_trim`
        # meant "before compaction and trim" when a fallback route answered and
        # "before trim" when the ordinary path did, on the same metrics key.
        state["trim_stats"][index] = shaping_stats(candidate_messages, request_messages)
        if left_out:   # `B1572`: only when there is something to say
            state["trim_stats"][index]["left_out"] = left_out
        if memories_left_out:   # `B1650`
            state["trim_stats"][index]["memories_left_out"] = memories_left_out
        state["compaction_stats"][index] = (
            shaping_stats(messages, candidate_messages) if was_compacted else {}
        )
        request = {"messages": request_messages}
        if temperature is not None:
            request["kwargs"] = {"temperature": pan_qwen_route_temperature(
                temperature, candidate_model, explicit_params)}
        if max_tokens is not None:
            request.setdefault("kwargs", {})["max_tokens"] = local_door_max_tokens(
                max_tokens, candidate_url)
        return request

    return factory, state


def _heard_recordings(ctx) -> list:
    """`B1566`. The turn's attachment records whose card says the selected
    model was given the recording itself (`reach: heard`, `B1290`)."""
    meta = getattr(getattr(ctx, "preprocessed", None), "attachment_meta", None) or []
    return [m for m in meta if isinstance(m, dict) and m.get("reach") == "heard"]


def _fallback_transcriber(chat_handler, owner):
    """`B1566`. `ChatHandler.transcribe_attachments`, for this person, as the
    candidate factory's *transcribe*; ``None`` when the handler has none."""
    fn = getattr(chat_handler, "transcribe_attachments", None)
    if fn is None:
        return None

    async def transcribe(att_ids):
        return await fn(att_ids, owner=owner)

    return transcribe


def _say_what_the_answering_model_got(ctx, session_id: str, words) -> Optional[list]:
    """`B1566`. When the candidate that answered was sent a recording in words
    rather than as sound, its card says so. ``words`` is that candidate's
    ``state["unheard"]`` (`{id: {"state", "note"}}`); the turn's attachment
    records — the dicts the saved user message holds — take it, and the saved
    row is rewritten (`_persist_message_metadata`), so a reload says what the
    live bubble says. Returns the records to announce again, or ``None`` when
    nothing changed."""
    if not words:
        return None
    meta = getattr(getattr(ctx, "preprocessed", None), "attachment_meta", None) or []
    changed = False
    for record in meta:
        said = words.get(record.get("id")) if isinstance(record, dict) else None
        if said:
            record["reach"] = said["state"]
            record["reach_note"] = said["note"]
            changed = True
    if not changed:
        return None
    row = getattr(ctx, "user_message", None)
    metadata = getattr(row, "metadata", None)
    if isinstance(metadata, dict) and metadata.get("_db_id"):
        _persist_message_metadata(session_id, metadata["_db_id"], metadata)
    return meta


def _ctx_shaping(ctx, step: str) -> dict:
    """The `ChatContext` figures for one shaping step, in `shaping_stats` shape.

    `getattr` with a default rather than attribute access: a `ChatContext` built
    before `P4-13` — and every test double standing in for one — has the trim
    four and not the compaction four, and a shaping report is never worth an
    `AttributeError` inside a live stream.
    """
    return {
        "messages_before": getattr(ctx, f"context_messages_before_{step}", 0) or 0,
        "messages_after": getattr(ctx, f"context_messages_after_{step}", 0) or 0,
        "tokens_before": getattr(ctx, f"context_tokens_before_{step}", 0) or 0,
        "tokens_after": getattr(ctx, f"context_tokens_after_{step}", 0) or 0,
    }


def _apply_shaping_metrics(metrics, ctx, *, route_trim=None, route_compaction=None):
    """`P4-13`. Put both shaping steps onto the record a reload is rebuilt from.

    The trim half of this existed as two near-identical blocks, one per stream
    branch, and the compaction half existed nowhere: `was_compacted` never
    reached the saved metrics at all, so a reloaded turn could not say that the
    earlier half of its own conversation had been summarised away.

    The route's per-candidate figures win over the context's when a fallback
    route answered, because the route that answered is the one whose window the
    prompt was shaped to.

    The flag and the figures are set independently on purpose. A compaction that
    happened is worth saying even when nothing measured it — an older
    `ChatContext`, or the deferred path before a candidate is chosen — and a
    `messages_before: 0` beside it would be a measurement rather than a
    silence.
    """
    trim = route_trim if _shaping_shrank(route_trim) else _ctx_shaping(ctx, "trim")
    if _shaping_shrank(route_trim) or getattr(ctx, "context_trimmed", False):
        metrics["context_trimmed"] = True
        metrics["context_messages_before_trim"] = trim.get("messages_before")
        metrics["context_messages_after_trim"] = trim.get("messages_after")
        metrics["context_tokens_before_trim"] = trim.get("tokens_before")
        metrics["context_tokens_after_trim"] = trim.get("tokens_after")
        # `B1572`. What it left out that the person relies on, beside what the
        # agent loop's own trim left out (`context_compactor.trim_metric_figures`,
        # already on an agent turn's metrics), each said once.
        left_out = list(metrics.get("context_trim_left_out") or [])
        for words in (route_trim.get("left_out") if _shaping_shrank(route_trim)
                      else getattr(ctx, "context_trim_left_out", None)) or []:
            if words not in left_out:
                left_out.append(words)
        if left_out:
            metrics["context_trim_left_out"] = left_out
    compaction = (
        route_compaction if _shaping_shrank(route_compaction) else _ctx_shaping(ctx, "compact")
    )
    if _shaping_shrank(route_compaction) or getattr(ctx, "was_compacted", False):
        metrics["context_compacted"] = True
    # `B921`: the keys are the compactor's, which the agent loop writes too.
    metrics.update(compaction_metric_figures(compaction))
    return metrics


def rag_frames(ctx) -> List[str]:
    """The turn's retrieval frames: what was found, or why nothing was looked for.

    `B1287`. The `rag_sources` frame went out only when there were sources, so
    a turn with the RAG chip on and the document index down carried no word
    that retrieval had not happened. Now such a turn carries one
    `rag_sources` frame with no sources and `off` — the sentence the RAG
    window shows (`rag_unavailable_reason`) — which the browser says once and
    puts on the chip (`static/js/ragNotice.js`). A turn that searched and
    found nothing above the threshold is not this: it sends nothing, as before.
    """
    if ctx.rag_sources:
        return [f"data: {json.dumps({'type': 'rag_sources', 'data': ctx.rag_sources})}\n\n"]
    off = getattr(ctx, "rag_off", "") or ""
    if off:
        return [f"data: {json.dumps({'type': 'rag_sources', 'data': [], 'off': off})}\n\n"]
    return []


def web_frames(ctx, web_sources) -> List[str]:
    """The turn's web-search frame: what was found, or that search was paused.

    `B492`. A turn whose web search the limiter held — every provider asked us
    to wait — carried no `web_sources` frame, and the chat said nothing: no
    sources, and no word that search had not happened. Now it carries one
    `web_sources` frame with no sources and `sync` (`throttle_sync`'s
    `{"source": "throttled", "retry_in": …}`), as `rag_frames` carries `off`;
    the browser says it with `runStatus.syncNotice`. A search that ran and
    found nothing is not this: it sends nothing, as before."""
    if web_sources:
        return [f"data: {json.dumps({'type': 'web_sources', 'data': web_sources})}\n\n"]
    sync = getattr(ctx, "web_sync", None)
    if sync:
        return [f"data: {json.dumps({'type': 'web_sources', 'data': [], 'sync': sync})}\n\n"]
    return []


def _compacted_event(context_length, stats=None) -> str:
    """`P4-13`. The compaction notice, with what the compaction cost.

    It carried `context_length` and nothing else, so the toast could say that
    older messages were summarised and never how many — the one irreversible
    step in context shaping was the one with no figures, while the reversible
    one beside it had four.

    The figures go in a `data` block because that is the shape the sibling
    `context_trimmed` event on the same stream already uses, and a renderer
    reading one nested and one flat is how two reports of one thing drift. The
    vocabulary is `context_trimmed`'s four keys rather than the manual
    `/sessions/{id}/compact` endpoint's `summarized`/`kept`: that is a REST
    response for a button the user pressed, this is the automatic step's notice
    beside the automatic trim's notice, and matching the event next to it is
    what lets one renderer draw both.

    `context_length` stays at the top level as well as inside `data`. It is the
    key this event has always shipped and removing it would be subtraction
    (`Law 1`); nothing in `static/` reads it today, so the copy costs an
    integer and buys every existing reader staying correct.
    """
    # `B921`: built by `compacted_frame`, which the agent loop's own notice
    # uses as well; it sent `context_length` alone.
    return f"data: {json.dumps(compacted_frame(context_length, stats))}\n\n"


def _candidate_index(candidates, actual_candidate) -> int:
    for index, candidate in enumerate(candidates):
        if candidate == actual_candidate:
            return index
    return 0


def _stream_set(session_id: str, **fields) -> None:
    """Update fields on the active-stream entry for `session_id`, or
    no-op if the entry has already been popped. Using .get() avoids a
    KeyError race between `if x in d` and `d[x]["k"] = v` if a sibling
    finally pops the key in between (which becomes possible the moment
    a coroutine cancellation reaches an inner cleanup before the
    outermost cleanup runs)."""
    rec = _active_streams.get(session_id)
    if rec is None:
        return
    rec.update(fields)


def _message_plain_text(content: Any) -> str:
    if isinstance(content, list):
        parts: List[str] = []
        for block in content:
            if isinstance(block, dict):
                text = block.get("text")
                if isinstance(text, str):
                    parts.append(text)
            elif isinstance(block, str):
                parts.append(block)
        return " ".join(parts)
    return str(content or "")


def _last_user_plain_text(messages: List[Dict[str, Any]]) -> str:
    for msg in reversed(messages or []):
        if msg.get("role") == "user":
            return _message_plain_text(msg.get("content"))
    return ""


def _apollo_space_pin(owner, session_id):
    """`B2400`. ``(space name, route guard)`` for a chat inside an Apollo space
    pinned to local models, else ``(None, None)``. Reads the database: call it
    off the event loop. A pin that cannot be read is logged and treated as no
    pin, as the check always did."""
    if not owner or not session_id:
        return None, None
    try:
        from src.apollo import spaces as _spaces
        _pdb = SessionLocal()
        try:
            name = _spaces.local_only_for_session(_pdb, owner, session_id)
        finally:
            _pdb.close()
        return name, _spaces.route_guard_for(name)
    except Exception as exc:  # noqa: BLE001
        logger.warning("Apollo space pin unread: %s", exc)
        return None, None


_LABEL_GUARD_UNREAD = ("This chat's labels could not be read, so it keeps to local models "
                       "for now. Switch to a local model to go on.")


def _label_route_guard(owner, session_id):
    """`B2416`. The route guard a labeled chat's turn runs under
    (`src/chat_labels.route_guard`), or None for an unlabeled chat. Reads the
    database: call it off the event loop. A read that fails holds the turn to
    local models, which only ever withholds."""
    if not session_id:
        return None
    try:
        from src.chat_labels import route_guard
        _ldb = SessionLocal()
        try:
            return route_guard(_ldb, session_id, owner)
        finally:
            _ldb.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("label route guard unread, holding the turn local: %s", type(exc).__name__)
        return _route_locality.RouteGuard(local_only=True, sentence=_LABEL_GUARD_UNREAD,
                                          session_id=session_id, owner=owner, label_set="unknown",
                                          external_tools=False)


def _turn_route_guard(owner, session_id):
    """``(space name, route guard)``: the Apollo space pin (`B2400`) and the
    chat's labels (`B2416`), the stricter of the two. Off the event loop."""
    name, space_guard = _apollo_space_pin(owner, session_id)
    label_guard = _label_route_guard(owner, session_id)
    if label_guard is None:
        return name, space_guard
    return name, label_guard.stricter(space_guard)


def _refuse_for_route(guard, url) -> None:
    """`B2418`. Before a labeled chat's turn starts: the chat's own model,
    asked of the turn's guard. A cloud provider not yet named to the owner
    answers 409 with the notice the composer shows (`B2419`); a model the
    labels keep out answers 409 with the sentence that says why. Off the
    event loop (it reads the configured endpoints and the chat's notices)."""
    if guard is None:
        return
    if getattr(guard, "locked", ""):
        # `B2425`. A label of this chat is locked: its key is not here.
        raise HTTPException(423, guard.locked)
    if guard.reach == "allow":
        return
    sentence, notice = _route_locality.screen(guard, url)
    if notice is not None:
        raise HTTPException(409, {"sentence": sentence, "notice": notice, "reason": "cloud_notice"})
    if sentence:
        raise HTTPException(409, sentence)


def _ensure_current_request_is_latest_user(
    messages: List[Dict[str, Any]], current_message: str, *, incognito: bool = False,
) -> List[Dict[str, Any]]:
    """Defensively keep detached streams grounded on the request that created them."""
    current = str(current_message or "").strip()
    if not current:
        return messages
    latest = _last_user_plain_text(messages).strip()
    if latest == current or current in latest or latest in current:
        return messages
    if incognito:
        # `B2097`. The log keeps what it is told; a Nobody turn's words are not told it.
        logger.warning(
            "[chat_stream] latest user context mismatch; appending current request for model call "
            "(Nobody: %d and %d characters, not logged)", len(latest), len(current),
        )
    else:
        logger.warning(
            "[chat_stream] latest user context mismatch; appending current request for model call. latest=%r current=%r",
            latest[:120],
            current[:120],
        )
    repaired = list(messages or [])
    repaired.append({"role": "user", "content": current})
    return repaired


_WEB_FOLLOWUP_RE = re.compile(
    r"^\s*(?:(?:can|could|would|will)\s+you\s+)?"
    r"(?:check|try\s+again|look(?:\s+now|\s+it\s+up)?|search(?:\s+now|\s+online|\s+it)?|"
    r"do\s+it|again|approved|approve(?:d)?|yes|ok(?:ay)?|proceed|go\s+ahead|"
    r"send(?:\s+it)?|submit(?:\s+it)?|email(?:\s+them|\s+it)?)\??\s*$",
    re.I,
)
_RECENT_WEB_CONTEXT_RE = re.compile(
    r"\b(?:weather|forecast|rain|raining|hourly|news|headlines|rate|exchange|currency|"
    r"price|current|latest|search|look\s+up|online)\b",
    re.I,
)
_RECENT_BROWSER_CONTEXT_RE = re.compile(
    r"\b(?:browser|browse|open\s+(?:the\s+)?(?:site|page|url|link)|click|"
    r"fill(?:\s+out)?|submit|send\s+(?:the\s+)?form|contact\s+form|web\s*form|"
    r"form\s+submission|playwright|automation)\b",
    re.I,
)
_BROWSER_MCP_TOOLS = {
    "mcp__builtin_browser__browser_navigate",
    "mcp__builtin_browser__browser_snapshot",
    "mcp__builtin_browser__browser_click",
    "mcp__builtin_browser__browser_type",
    "mcp__builtin_browser__browser_fill_form",
    "mcp__builtin_browser__browser_select_option",
    "mcp__builtin_browser__browser_press_key",
    "mcp__builtin_browser__browser_wait_for",
    "mcp__builtin_browser__browser_take_screenshot",
    "mcp__builtin_browser__browser_drag",
    "mcp__builtin_browser__browser_navigate_back",
    "mcp__builtin_browser__browser_close",
}


def _recent_session_text(sess, limit: int = 8, max_chars: int = 2000) -> str:
    history = getattr(sess, "history", None) or getattr(sess, "_history", None) or []
    chunks: List[str] = []
    for msg in history[-limit:]:
        content = getattr(msg, "content", None)
        if content is None and isinstance(msg, dict):
            content = msg.get("content")
        text = _message_plain_text(content).strip()
        if text:
            chunks.append(text)
    return " ".join(chunks)[-max_chars:]


def _is_contextual_web_followup(message: str, sess) -> bool:
    """Treat short retry/check replies as web lookups when recent context was web."""
    if not message or not _WEB_FOLLOWUP_RE.search(message):
        return False
    return bool(_RECENT_WEB_CONTEXT_RE.search(_recent_session_text(sess)))


def _is_contextual_browser_followup(message: str, sess) -> bool:
    """Treat short retry replies as browser tasks when recent context was forms/browser automation."""
    if not message or not _WEB_FOLLOWUP_RE.search(message):
        return False
    return bool(_RECENT_BROWSER_CONTEXT_RE.search(_recent_session_text(sess, limit=12, max_chars=4000)))


def _resolve_request_workspace(request, raw_value) -> tuple:
    """Resolve the posted workspace for this request: (workspace, rejected).

    Privilege is checked BEFORE the path ever touches the filesystem. Only
    admin/single-user callers can use the workspace-backed file/shell tools,
    so only they get vet_workspace() and the workspace_rejected signal. For
    any other caller the submitted value is dropped uniformly, with no vetting
    and no event: otherwise the presence/absence of workspace_rejected would
    let a non-admin chat caller probe which host paths exist.

    vet_workspace rejects non-directories, sensitive roots (.ssh, .gnupg,
    ...), and filesystem roots; on rejection there is no confinement and the
    default tool-path allowlist applies. The rejected value is surfaced so the
    stream can tell an admin client (which believes a workspace is active)
    that it was dropped.
    """
    requested = (raw_value or "").strip()
    if not requested:
        return "", ""
    from src.tool_security import owner_is_admin
    if not owner_is_admin(get_current_user(request)):
        return "", ""
    from src.tool_execution import vet_workspace
    workspace = vet_workspace(requested) or ""
    return workspace, (requested if not workspace else "")


def _works_in_workstation(request) -> bool:
    """`B968`: does this person's shell and file work run in their workstation?
    Then a workspace is a folder in their workstation home (`D-2026-10-01-01`).
    A bearer token is the `api` pseudo-user here and may not (`B70`)."""
    from src.workstation_access import routes_tools
    state = getattr(getattr(request, "app", None), "state", None)
    return routes_tools(get_current_user(request),
                        auth_manager=getattr(state, "auth_manager", None))


WORKSTATION_WORKSPACE_GONE = ("Workspace {path} is not a folder in your workstation; the "
                              "agent's tools start in your workstation home.")


async def _resolve_posted_workspace(request, raw_value) -> tuple:
    """The posted workspace, resolved where this person's tools run: `(workspace,
    rejected)`, as `_resolve_request_workspace` answers for this machine.

    `B968`. With the workstation on, it is vetted by the workstation
    (`workstation_tools.vet_workspace`): a folder in the person's home, which
    is anyone who may use the workstation and not only an admin — it maps
    their own home, not this machine. A workstation that does not answer binds
    nothing and rejects nothing: every routed tool will say it is down."""
    requested = (raw_value or "").strip()
    if requested and _works_in_workstation(request):
        from src.agent_tools.workstation_tools import vet_workspace as vet_in_workstation
        from src.workstation_client import WorkstationError
        try:
            vetted = await vet_in_workstation(get_current_user(request), requested)
        except WorkstationError:
            return "", ""
        return (vetted, "") if vetted else ("", requested)
    return _resolve_request_workspace(request, raw_value)


_ABS_PATH_RE = re.compile(r"(?<!\S)(~?/[^\"'\s`<>]+)")
_LOCAL_FILE_TASK_RE = re.compile(
    r"\b(?:file|folder|directory|path|workspace|repo|project|movie|video|"
    r"subtitle|subtitles|srt|vtt|ass|download|save|rename|move|copy|extract|"
    r"convert|ffmpeg|run|execute|open|read|inspect|fix|debug|test|build)\b",
    re.IGNORECASE,
)


def _resolve_workspace_from_message_path(request, message: str) -> tuple[str, str]:
    """Auto-bind a workspace only when the user names an explicit safe path.

    This is intentionally deterministic rather than LLM/RAG-driven: RAG can
    choose the tool family, but filesystem binding must not let a prompt infer
    or probe arbitrary host paths. For a file path, bind its parent directory.
    For a directory path, bind that directory.
    """
    text = str(message or "")
    if not text or not _LOCAL_FILE_TASK_RE.search(text):
        return "", ""
    if _works_in_workstation(request):
        # `B968`: a path on this machine is a folder the person's tools never
        # reach. Not bound, and not a reason to promote the turn.
        return "", ""

    from src.tool_security import owner_is_admin
    if not owner_is_admin(get_current_user(request)):
        return "", ""

    from src.tool_execution import vet_workspace

    for match in _ABS_PATH_RE.finditer(text):
        raw = match.group(1).rstrip(".,;:)]}")
        expanded = os.path.realpath(os.path.expanduser(raw))
        candidates = [expanded]
        if os.path.isfile(expanded):
            candidates.insert(0, os.path.dirname(expanded))
        for candidate in candidates:
            workspace = vet_workspace(candidate) or ""
            if workspace:
                return workspace, ""
    return "", ""


async def _resolve_message_path_workspace(request, message: str) -> tuple[str, str]:
    """`_resolve_workspace_from_message_path`, asked where this person's tools
    run: `(workspace, "")`.

    `B986`. With the workstation on, a path the message names — "fix
    ~/proj/app.py", "look in /home/pw-…/proj" — is looked up in the person's
    workstation (`workstation_tools.workspace_named`: the folder, or a file's
    folder, vetted as the posted workspace is) and binds that folder for the
    turn, as a host path does for an admin here. Anyone the workstation answers
    for, not only an admin: it binds a folder of their own home, the picker's
    reach. A workstation that does not answer binds nothing — every routed tool
    will say it is down. With the workstation off, the host rule as it was."""
    text = str(message or "")
    if not text or not _LOCAL_FILE_TASK_RE.search(text):
        # The host rule's own first test, asked before anything else is: a
        # message that names no task binds nothing on either machine.
        return "", ""
    if not _works_in_workstation(request):
        return _resolve_workspace_from_message_path(request, message)
    from src.agent_tools.workstation_tools import workspace_named
    from src.workstation_client import WorkstationError
    owner = get_current_user(request)
    for match in _ABS_PATH_RE.finditer(text):
        raw = match.group(1).rstrip(".,;:)]}")
        try:
            workspace = await workspace_named(owner, raw)
        except WorkstationError:
            return "", ""
        if workspace:
            return workspace, ""
    return "", ""


def _session_url_matches_endpoint(session_url: str, endpoint_base: str) -> bool:
    # One matcher (`Law 7`): `src/endpoint_resolver.endpoint_matches_url`,
    # which a task's model check uses too (`D-2026-10-07-02` §1).
    from types import SimpleNamespace
    from src.endpoint_resolver import endpoint_matches_url
    return endpoint_matches_url(SimpleNamespace(base_url=endpoint_base), session_url)



# ── `B2562` · someone else's chat ───────────────────────────────────────────

def _verify_sender(request: Request, session_id: str) -> bool:
    """The chat's owner, or someone its owner let send to it
    (`src/chat_participants.py`). False for the owner's own turn, True for a
    guest's; anyone else gets the owner check's own *not found*."""
    try:
        _verify_session_owner(request, session_id)
        return False
    except HTTPException as e:
        if e.status_code != 404:
            raise
        if _participants.sender_role(session_id, effective_user(request)) == "editor":
            return True
        raise


def _names_attachments(body, form_value) -> bool:
    if body and isinstance(body.get("attachments"), list):
        return bool(body["attachments"])
    if not form_value:
        return False
    try:
        return bool(json.loads(form_value))
    except Exception:
        return True


def _refuse_guest_turn(sess, user: str, *, incognito: bool, attachments: bool, compare: bool) -> None:
    """What a guest turn can't be. A Nobody turn keeps nothing, so it has no
    place in a chat others read (C17); a file is read from its sender's own
    uploads, which the chat's other people can't open; Compare runs in one's
    own chats. And it runs on the chat's model only where that model is the
    whole install's, never the owner's own key."""
    if incognito:
        raise HTTPException(409, "A Nobody turn keeps nothing, so it can't be sent into a chat other people read.")
    if attachments:
        raise HTTPException(400, "Files can't be sent into someone else's chat yet. Paste the words instead.")
    if compare:
        raise HTTPException(400, "Compare runs only in your own chats.")
    why = _participants.model_refusal(sess, user)
    if why:
        raise HTTPException(409, why)
    why = _participants.key_refusal(sess.id, user)   # `B2563`
    if why:
        raise HTTPException(423, why)
    ok, why = _participants.may_send(sess.id, user, getattr(sess, "endpoint_url", ""))
    if not ok:
        raise HTTPException(402, why)


def _clear_orphaned_session_endpoint(sess, owner: str | None = None) -> bool:
    """Clear a session model if its endpoint was deleted from ModelEndpoint."""
    if not getattr(sess, "endpoint_url", ""):
        return False
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        endpoints = q.all()
        for ep in endpoints:
            if _session_url_matches_endpoint(sess.endpoint_url or "", ep.base_url or ""):
                return False
        db_session = db.query(DBSession).filter(DBSession.id == sess.id).first()
        if db_session:
            db_session.endpoint_url = ""
            db_session.model = ""
            db_session.updated_at = utcnow_naive()
            db.commit()
        sess.endpoint_url = ""
        sess.model = ""
        sess.headers = {}
        return True
    except Exception as e:
        logger.warning("Failed to clear orphaned session endpoint", exc_info=e)
        db.rollback()
        return False
    finally:
        db.close()


def _endpoint_cache_contains_model(endpoint, model: str) -> bool:
    """Return True when a populated endpoint model cache includes ``model``.

    Empty/malformed caches are treated as unknown rather than a negative match
    so older image endpoints without cached models still work.
    """
    raw = getattr(endpoint, "cached_models", None)
    if not raw:
        return True
    try:
        models = json.loads(raw) if isinstance(raw, str) else raw
    except Exception as e:
        logger.warning("Failed to parse cached models list, treating as containing model", exc_info=e)
        return True
    if not isinstance(models, list) or not models:
        return True
    wanted = (model or "").strip()
    return wanted in {str(item).strip() for item in models}


def _is_image_generation_session(sess, owner: str | None = None) -> bool:
    """Whether this chat session should bypass text chat and generate images.

    Model-name prefixes are explicit image models. Endpoint type is only used
    when the current session endpoint actually matches that image endpoint, and
    when a populated endpoint model cache includes the selected model. This
    prevents an image endpoint on the same host from misrouting ordinary text
    models into the image-generation path.
    """
    model = (getattr(sess, "model", "") or "").strip()
    if looks_like_image_generation_model(model):
        return True

    endpoint_url = (getattr(sess, "endpoint_url", "") or "").strip()
    if not endpoint_url:
        return False

    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        endpoints = q.all()
        for endpoint in endpoints:
            if (getattr(endpoint, "model_type", None) or "llm") != "image":
                continue
            if not _session_url_matches_endpoint(endpoint_url, getattr(endpoint, "base_url", "") or ""):
                continue
            if _endpoint_cache_contains_model(endpoint, model):
                return True
    except Exception:
        return False
    finally:
        db.close()
    return False


def _first_image_attachment(chat_handler, att_ids: List[str], owner: str | None = None) -> Optional[Dict[str, Any]]:
    """Return the first attached image file that this owner can read."""
    upload_handler = getattr(chat_handler, "upload_handler", None)
    if not upload_handler:
        return None
    for att_id in att_ids or []:
        try:
            info = upload_handler.resolve_upload(att_id, owner=owner)
        except Exception as e:
            logger.warning("Failed to resolve image edit upload %s", att_id, exc_info=e)
            continue
        if not info:
            continue
        name = info.get("name") or info.get("original_name") or info.get("id") or ""
        mime = info.get("mime", "")
        try:
            if upload_handler.is_image_file(name, mime):
                return info
        except Exception:
            continue
    return None


# `D-2026-10-07-02` §1: "Started a chat with no model fails clearly, and
# states why." The composer's words (`P23-04`'s *No model yet.*) and where a
# model is added, said the same to everyone: it names the label, and does not
# claim the reader holds that door (Added Models is an admin's) — the composer
# says the member's version itself (`chat.js` `_sayNoModel`).
NO_MODEL_SENTENCE = "No model yet. Models are added in Settings → Added Models."


def _any_endpoint_for(owner: str | None) -> bool:
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)  # noqa: E712
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        return q.first() is not None
    finally:
        db.close()


def _require_usable_model(request: Request, sess, owner: str | None = None) -> None:
    """Refuse a chat whose model no endpoint lists right now — before any work.

    `D-2026-10-07-02` §1 (`B1259`): a model is used only while an enumeration
    that succeeded names it. Measured on `fcd559e`: a chat whose endpoint had
    stopped answering was sent anyway (the picker still offered the names it
    listed before) and failed after the model call timed out; a chat on a
    model its server no longer listed went to the server and came back a 404
    in the provider's words. Now it is refused here with one sentence: what
    happened, then what to do (Doc 2 § 5, rule 7), read by the composer
    through `readRefusal` (C-ERR).

    An endpoint that lists nothing is asked once more before refusing
    (`relist_endpoint`, within its 30 s back-off) — a server that came back
    since its last listing is not refused on a stale answer.
    """
    from routes.model_routes import offered_models, relist_endpoint, unusable_model_sentence

    model = (getattr(sess, "model", "") or "").strip()
    endpoint_url = (getattr(sess, "endpoint_url", "") or "").strip()
    if not model or not endpoint_url:
        if not _any_endpoint_for(owner):
            raise HTTPException(400, NO_MODEL_SENTENCE)
        raise HTTPException(400, "No model chosen for this chat. Pick one from the model menu.")
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)  # noqa: E712
        if owner:
            from src.auth_helpers import owner_filter
            q = owner_filter(q, ModelEndpoint, owner)
        ep = next((cand for cand in q.all()
                   if _session_url_matches_endpoint(endpoint_url, cand.base_url or "")), None)
    finally:
        db.close()
    if ep is None:
        raise HTTPException(409, unusable_model_sentence(None, model))
    if model in offered_models(ep):
        return
    if not offered_models(ep):
        relist_endpoint(ep.id, timeout=5.0)
        db = SessionLocal()
        try:
            ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep.id).first() or ep
        finally:
            db.close()
        if model in offered_models(ep):
            return
        raise HTTPException(503, unusable_model_sentence(ep, model))
    raise HTTPException(409, unusable_model_sentence(ep, model))


def _recover_empty_session_model(sess, session_id: str, owner: str | None = None) -> bool:
    """Re-populate sess.model from the matching endpoint's cached models.

    Covers the window between endpoint setup and the first chat send: the
    picker showed a model in the dropdown but the session record never got
    written (Issue #587 — UI uses the cached endpoint list, not s.model).
    For ChatGPT Subscription, also repairs stale OpenAI API model names such as
    ``gpt-5`` that are not accepted by the Codex-backed ChatGPT account route.
    """
    current_model = (getattr(sess, "model", "") or "").strip()
    endpoint_url = (getattr(sess, "endpoint_url", "") or "").strip()
    is_chatgpt_subscription = False
    if current_model:
        try:
            from src.chatgpt_subscription import is_chatgpt_subscription_base
            is_chatgpt_subscription = is_chatgpt_subscription_base(endpoint_url)
            if not is_chatgpt_subscription:
                return False
        except Exception:
            return False
    db = SessionLocal()
    try:
        # Prefer the endpoint whose base URL matches the session — we know the
        # user already pointed this session at that endpoint, so its first
        # cached model is the most defensible default.
        ep = None
        if getattr(sess, "endpoint_url", ""):
            q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
            if owner:
                from src.auth_helpers import owner_filter
                q = owner_filter(q, ModelEndpoint, owner)
            endpoints = q.all()
            for cand in endpoints:
                if _session_url_matches_endpoint(sess.endpoint_url or "", cand.base_url or ""):
                    ep = cand
                    break
        if not ep:
            return False
        if not is_chatgpt_subscription:
            try:
                from src.chatgpt_subscription import is_chatgpt_subscription_base
                is_chatgpt_subscription = is_chatgpt_subscription_base(getattr(ep, "base_url", "") or endpoint_url)
            except Exception:
                is_chatgpt_subscription = False
        try:
            cached = json.loads(ep.cached_models) if isinstance(ep.cached_models, str) else (ep.cached_models or [])
        except Exception as e:
            logger.warning("Failed to parse cached_models for endpoint %r", getattr(ep, "id", "?"), exc_info=e)
            cached = []
        if not cached:
            visible = []
        else:
            try:
                visible = _visible_models(cached, getattr(ep, "hidden_models", None))
            except Exception:
                visible = cached
        if current_model and current_model in {str(item).strip() for item in visible}:
            return False
        if is_chatgpt_subscription:
            live_models = []
            if getattr(ep, "provider_auth_id", None):
                try:
                    from src.chatgpt_subscription import fetch_available_models
                    from src.endpoint_resolver import resolve_endpoint_runtime
                    _base, api_key = resolve_endpoint_runtime(ep, owner=owner)
                    if api_key:
                        live_models = fetch_available_models(api_key)
                        if live_models:
                            ep.cached_models = json.dumps(live_models)
                            db.commit()
                except Exception:
                    live_models = []
            # ChatGPT Subscription recovery must use the live Codex catalog.
            # Cached rows are only trusted above to avoid revalidating a model
            # that is already present in the visible picker list.
            cached = live_models
            if not cached:
                return False
            try:
                visible = _visible_models(cached, getattr(ep, "hidden_models", None))
            except Exception:
                visible = cached
            if current_model and current_model in {str(item).strip() for item in visible}:
                return False
        if not visible:
            return False
        model = visible[0]
        if not isinstance(model, str) or not model.strip():
            return False
        model = model.strip()
        # Persist so the next request, websocket reconnect, or page reload
        # picks up the same model (we'd otherwise re-pick on every send
        # and silently switch on the user if the cached order shifts).
        db_session_q = db.query(DBSession).filter(DBSession.id == session_id)
        if owner:
            db_session_q = db_session_q.filter(_owned(DBSession, owner))
        db_session = db_session_q.first()
        if db_session:
            db_session.model = model
            db_session.updated_at = utcnow_naive()
            db.commit()
        sess.model = model
        logger.info(
            "Recovered session model for %s — picked %r from endpoint %s",
            session_id, model, ep.id,
        )
        return True
    except Exception as e:
        db.rollback()
        logger.warning("Failed to recover empty session model for %s: %s", session_id, e)
    return False


def _selected_registered_endpoint(
    endpoint_id: str,
    endpoint_url: str,
    *,
    owner: str | None = None,
):
    """The registered, enabled endpoint the browser selected, as `(chat_url,
    headers)`, or `None` if it names none the caller may use.

    Taken out of `_reconcile_selected_route_from_request` unchanged by `P7-10`,
    so `GET /api/chat/agent-limits` resolves a selection exactly as a send will
    — an id first, else a URL matched against the owner's endpoints — rather
    than with a second lookup that could land on a different endpoint. Raises
    only what the database raises; both callers decide what a failure means.
    """
    from src.auth_helpers import owner_filter
    from src.endpoint_resolver import build_headers, normalize_base
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)
        if endpoint_id:
            q = q.filter(ModelEndpoint.id == endpoint_id)
        if owner:
            q = owner_filter(q, ModelEndpoint, owner)
        candidates = q.all() if endpoint_url and not endpoint_id else [q.first()]
        ep = None
        for cand in candidates:
            if not cand:
                continue
            if endpoint_id or _session_url_matches_endpoint(endpoint_url, cand.base_url or ""):
                ep = cand
                break
        if not ep:
            return None
        return (
            build_chat_url(normalize_base(ep.base_url or "")),
            build_headers(ep.api_key or "", ep.base_url or "") if ep.api_key else {},
        )
    finally:
        db.close()


def _reconcile_selected_route_from_request(
    request: Request,
    sess,
    session_id: str,
    form_data,
    owner: str | None = None,
) -> bool:
    """Apply the model route the browser selected before streaming.

    The frontend creates a pending chat first and only materializes it on first
    send. Startup/default-model refreshes can race with that UI state, so the
    stream request includes the route that was selected at click/send time.
    Trust only registered endpoint ids, or the session's existing endpoint URL.
    """
    selected_model = str(form_data.get("selected_model") or "").strip()
    selected_endpoint_id = str(form_data.get("selected_endpoint_id") or "").strip()
    selected_endpoint_url = str(form_data.get("selected_endpoint_url") or "").strip()
    if not selected_model:
        return False

    endpoint_url = ""
    headers = None
    if selected_endpoint_id or selected_endpoint_url:
        try:
            resolved = _selected_registered_endpoint(
                selected_endpoint_id, selected_endpoint_url, owner=owner,
            )
        except Exception as e:
            logger.warning("Failed to resolve selected endpoint %s/%s for %s: %s", selected_endpoint_id, selected_endpoint_url, session_id, e)
            return False
        if not resolved:
            return False
        endpoint_url, headers = resolved

    if not endpoint_url:
        return False

    if (
        selected_model == (getattr(sess, "model", "") or "")
        and endpoint_url == (getattr(sess, "endpoint_url", "") or "")
    ):
        return False

    sess.model = selected_model
    sess.endpoint_url = endpoint_url
    sess.headers = headers or {}
    db = SessionLocal()
    try:
        db_session = db.query(DBSession).filter(DBSession.id == session_id).first()
        if db_session:
            db_session.model = selected_model
            db_session.endpoint_url = endpoint_url
            db_session.headers = sess.headers or {}
            db_session.updated_at = utcnow_naive()
            db.commit()
    finally:
        db.close()
    logger.info("Reconciled selected route for %s: model=%r endpoint=%s", session_id, selected_model, redact_url(endpoint_url))
    return True


def _set_user_time_from_request(request: Request) -> None:
    """Copy browser timezone headers into the per-request context.

    This is intentionally ephemeral: it is used only while building prompts
    and running tools for this request. It is not persisted or logged.
    """
    try:
        tz_offset = request.headers.get("x-tz-offset")
        tz_name = request.headers.get("x-tz-name")
        from src.user_time import clear_user_time_context, set_user_tz_name, set_user_tz_offset

        clear_user_time_context()
        if tz_offset is not None:
            set_user_tz_offset(tz_offset)
        if tz_name:
            set_user_tz_name(tz_name)
    except Exception:
        pass


def setup_chat_routes(
    session_manager,
    chat_handler,
    chat_processor,
    memory_manager,
    research_handler,
    upload_handler,
    memory_vector=None,
    webhook_manager=None,
    skills_manager=None,
) -> APIRouter:
    # B70. Every chat surface requires the `chat` scope when the caller is a
    # bearer token; a browser session is unaffected.
    router = APIRouter(
        tags=["chat"],
        dependencies=[Depends(require_chat_api_token_scope)],
    )

    # `P12-10`. The store decides a lapsed approval is denied; this is the half
    # that makes the denial visible to whatever asked. Registered here because
    # this function runs once at boot and owns `_mark_tool_approval_resolved` —
    # a listener nothing registers is `Law 13`'s backend with no caller.
    # Registration is idempotent, so the test suite building the router several
    # times does not write a denial several times.
    register_approval_expiry_listener(deny_expired_tool_approval)

    # ------------------------------------------------------------------ #
    # POST /api/chat (non-streaming)
    # ------------------------------------------------------------------ #
    @router.post("/api/chat", response_model=Dict[str, Any])
    async def chat_endpoint(request: Request, chat_request: ChatRequest) -> Dict[str, Any]:
        require_api_token_scope(request, "chat")
        _set_user_time_from_request(request)
        _mark_turn_start()   # P14-02 — the clock read at accumulate_token_usage

        message = chat_request.message
        session = chat_request.session
        att_ids = chat_request.attachments or []
        use_web = chat_request.use_web
        use_research = chat_request.use_research
        time_filter = chat_request.time_filter
        preset_id = chat_request.preset_id

        # Verify the caller owns this session before loading it.
        # Without this, any authenticated user can post into another user's chat.
        await asyncio.to_thread(_verify_session_owner, request, session)

        try:
            sess = session_manager.get_session(session)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        owner = effective_user(request)

        # `B1580`: the endpoints table, the chat's row and today's message
        # count, read in a worker thread rather than on the event loop.
        def _settle_the_model_and_gate():
            if _clear_orphaned_session_endpoint(sess, owner=owner):
                raise HTTPException(400, "Selected model endpoint was removed. Pick another model in Settings.")

            # Empty model + live endpoint = setup race (Issue #587). Repair from
            # the endpoint's cached model list before privilege checks, which
            # otherwise see "" and behave inconsistently with the allowlist.
            _recover_empty_session_model(sess, session, owner=owner)
            # `D-2026-10-07-02` §1: no model, or one nothing lists → a 4xx that
            # says why, never a silent default.
            _require_usable_model(request, sess, owner=owner)

            # Same allowed_models + daily-cap gate as chat_stream (mirror so the
            # non-streaming path can't be used to bypass).
            _enforce_chat_privileges(request, sess)

        await asyncio.to_thread(_settle_the_model_and_gate)

        # `B2402`. This door ignored Nobody mode: the turn was kept, recalled
        # memory and fed it. The server decides the turn's policy from the
        # chat, as `/api/chat_stream` does, and the request's `incognito` can
        # only make it stricter. The Apollo space pin holds this door too.
        turn_policy = _nobody.policy_of(bool(chat_request.incognito)).stricter(
            await asyncio.to_thread(_nobody.session_policy, sess))
        incognito = not turn_policy.keeps_history
        _pinned_space, _route_guard = await asyncio.to_thread(_turn_route_guard, owner, session)
        # `B2418`: a labeled chat's own model, held to its labels before anything is sent.
        await asyncio.to_thread(_refuse_for_route, _route_guard, sess.endpoint_url)
        if _pinned_space:
            from src.apollo import spaces as _spaces

            from src.apollo.errors import ApolloRefused as _Refused
            try:
                await asyncio.to_thread(_spaces.require_local, _pinned_space, sess.endpoint_url)
            except _Refused as _no:
                raise HTTPException(_no.status, _no.sentence)

        async def _answer() -> Dict[str, Any]:

            tool_policy = build_effective_tool_policy(last_user_message=message)
            allow_tool_preprocessing = not tool_policy.block_all_tool_calls

            # Inline memory command
            memory_response = None
            if turn_policy.shared_memory_write and not tool_policy.blocks("manage_memory"):
                memory_response = await chat_handler.handle_memory_command(sess, message)
            if memory_response:
                return {"response": memory_response}

            # `B1598`: the endpoint and fallback rows, read in a worker thread.
            foreground_policy = await asyncio.to_thread(
                resolve_foreground_model_policy,
                owner=owner,
                allowed_models=_allowed_models_for_request(request),
            )

            # Build shared context (preset, preprocess, preface, compact)
            ctx = await build_chat_context(
                sess, request, chat_handler, chat_processor,
                message=message,
                session_id=session,
                preset_id=preset_id,
                att_ids=att_ids,
                use_web=use_web,
                time_filter=time_filter,
                incognito=incognito,   # `B2402`
                webhook_manager=webhook_manager,
                allow_tool_preprocessing=allow_tool_preprocessing,
                defer_context_shaping=foreground_policy.enabled,
            )

            # Research injection
            research_blocked_by_policy = (
                tool_policy.blocks("trigger_research")
                or tool_policy.blocks("manage_research")
            )
            if use_research and not research_blocked_by_policy and turn_policy.library:
                try:
                    _r_ep, _r_model, _r_headers = _resolve_research_endpoint(sess)
                    research_ctx = await research_handler.call_research_service(
                        message, _r_ep, _r_model, llm_headers=_r_headers,
                        owner=owner,  # `DR-2`: scopes the library search
                    )
                    research_message = untrusted_context_message("research context", research_ctx)
                    ctx.messages.insert(len(ctx.preface), research_message)
                    if foreground_policy.enabled:
                        getattr(ctx, "route_messages", ctx.messages).insert(
                            len(ctx.preface),
                            research_message,
                        )
                except Exception as e:
                    logger.error(f"Research failed: {e}")

            # `B1598`: both read the endpoint rows — in a worker thread.
            foreground_candidates = await asyncio.to_thread(
                build_foreground_model_candidates,
                sess.endpoint_url,
                sess.model,
                sess.headers,
                owner=owner,
                policy=foreground_policy,
            )
            route_descriptors = await asyncio.to_thread(
                build_foreground_route_descriptors,
                sess.endpoint_url,
                sess.model,
                sess.headers,
                owner=owner,
                policy=foreground_policy,
                selected_endpoint_id=chat_request.selected_endpoint_id,
            )
            candidate_request_factory = None
            selected_context_length = getattr(ctx, "context_length", 0)
            candidate_request_state = {
                "context_lengths": {0: selected_context_length},
                "requests": {0: ctx.messages},
                "trim_stats": {},
            }
            request_messages = ctx.messages
            # `P2-13`. Whether the preset's temperature is the person's. Read
            # through `getattr` like the `P4-13` shaping figures, so a context
            # double without the field asks for nothing rather than raising.
            explicit_params = getattr(ctx.preset, "explicit_params", frozenset())
            if foreground_policy.enabled:
                request_messages = getattr(ctx, "route_messages", ctx.messages)
                candidate_request_factory, candidate_request_state = _chat_candidate_request_factory(
                    request_messages,
                    selected_context_length,
                    session=sess,
                    owner=owner,
                    temperature=ctx.preset.temperature,
                    explicit_params=explicit_params,
                    max_tokens=ctx.preset.max_tokens,
                    heard=_heard_recordings(ctx),   # `B1566`, as on the stream
                    transcribe=_fallback_transcriber(chat_handler, owner),
                )
            requested_model = sess.model
            # `B934`'s ceiling asks the endpoint row whether it is local — read in a
            # worker thread (`B1598`) before the call it sizes.
            _door_max_tokens = await asyncio.to_thread(
                local_door_max_tokens, ctx.preset.max_tokens, sess.endpoint_url)
            # `B1653`. The memories this turn sent have their use count raised once
            # it is settled which request answered: with a fallback chain each
            # candidate's request is trimmed on its own, and a memory the answering
            # one's trim left out was never received (`B1650`). A turn no candidate
            # answered counts what it was built with, as the stream's does.
            _turn_memories = getattr(ctx, "used_memories", None)
            try:
                reply, actual_candidate, actual_model = await llm_call_async_with_route_fallback(
                    foreground_candidates,
                    request_messages,
                    fallback_statuses=foreground_policy.eligible_statuses,
                    candidate_request_factory=candidate_request_factory,
                    # `B935`. The selected model's temperature: a `pantheon-qwen3`
                    # model is held at the finetune's 0.2 unless the person chose the
                    # number, as on the agent path. With fallbacks on, the factory
                    # sets each candidate's own.
                    temperature=pan_qwen_route_temperature(
                        ctx.preset.temperature, sess.model, explicit_params),
                    # `B934`. The ceiling a person typed for local inference, on a
                    # local endpoint — the agent path's rule; with none typed, the
                    # preset's number as before. The factory sets each fallback's own.
                    max_tokens=_door_max_tokens,
                    # `B1029`'s resend on this door too (`B1087`): a server
                    # that refuses the length and states what it can serve is asked
                    # for that (`D-2026-10-02-01` §2).
                    max_tokens_floor=ctx.preset.max_tokens,
                    prompt_type=preset_id,
                    session_id=session,
                    # `P2-13`. So a local MiniMax endpoint honours a chosen temperature
                    # rather than clamping it to 0.2.
                    explicit_params=explicit_params,
                )
                actual_index = _candidate_index(foreground_candidates, actual_candidate)
                _turn_memories = memories_sent(_turn_memories, (candidate_request_state.get(
                    "trim_stats", {}).get(actual_index) or {}).get("memories_left_out"))
            finally:
                await count_turn_memories(chat_processor, _turn_memories)
            apply_compaction_state(
                sess,
                candidate_request_state.get("compactions", {}).get(actual_index),
            )
            # `B1566`. A fallback that does not hear answered: the card says what
            # it was given instead of the recording.
            if not incognito:   # `B2402`: a Nobody turn writes no history row
                await asyncio.to_thread(  # `B1598`: it writes the card's history row
                    _say_what_the_answering_model_got,
                    ctx, session, candidate_request_state.get("unheard", {}).get(actual_index))
            requested_route = route_descriptors[0]
            actual_route = route_descriptors[actual_index]
            # `P4-13`. Through the same two functions the streaming path uses. This
            # site had its own inline copy of the shrank predicate and reported only
            # a `context_trimmed` bool — and because the factory's `trim_stats` used
            # to start before compaction, that bool said "trimmed" on a turn that
            # had only been compacted. Both steps, both named, one predicate.
            _nonstream_metadata = {
                "model": actual_model,
                "requested_model": requested_model,
                "endpoint_id": actual_route.get("endpoint_id"),
                "endpoint_label": actual_route.get("endpoint_label"),
                "requested_endpoint_id": requested_route.get("endpoint_id"),
                "requested_endpoint_label": requested_route.get("endpoint_label"),
                "context_length": candidate_request_state["context_lengths"].get(
                    actual_index,
                    selected_context_length,
                ),
            }
            _apply_shaping_metrics(
                _nonstream_metadata,
                ctx,
                route_trim=candidate_request_state.get("trim_stats", {}).get(actual_index, {}),
                route_compaction=candidate_request_state.get("compaction_stats", {}).get(
                    actual_index, {},
                ),
            )
            _nonstream_metadata.setdefault("context_trimmed", False)
            # `B2420`: a labeled chat's reply says where it was answered; an
            # unlabeled one carries no badge, as on the stream door.
            _badge = (actual_route.get("locality")
                      if getattr(_route_guard, "label_set", "") else None)
            if _badge:
                _nonstream_metadata["locality"] = _badge
            _clean_reply, _clean_md = clean_thinking_for_save(
                reply,
                _nonstream_metadata,
            )
            if incognito:
                # `B2402`: the reply joins the request-local transcript the
                # person's message went to, and nothing is written.
                from routes.chat_helpers import _append_incognito_message
                _append_incognito_message(session, "assistant", _clean_reply, _clean_md)
            else:
                sess.add_message(ChatMessage("assistant", _clean_reply, metadata=_clean_md))

                from core.database import update_session_last_accessed
                await asyncio.to_thread(update_session_last_accessed, session)  # `B1580`
                session_manager.save_sessions()

            # Background tasks (memory, webhook, auto-name)
            await run_post_response_tasks(
                sess, session_manager, session, message, reply, None,
                ctx.uprefs, memory_manager, memory_vector, webhook_manager,
                incognito=incognito,   # `B2402`
                character_name=ctx.preset.character_name,
                owner=ctx.user,
                allow_background_extraction=not tool_policy.block_all_tool_calls,
            )

            return {
                "response": reply,
                "requested_model": requested_model,
                "model": actual_model,
                "requested_endpoint_id": requested_route.get("endpoint_id"),
                "requested_endpoint_label": requested_route.get("endpoint_label"),
                "endpoint_id": actual_route.get("endpoint_id"),
                "endpoint_label": actual_route.get("endpoint_label"),
                **({"locality": _badge} if _badge else {}),   # `B2420`
            }

        with _nobody.turn_scope(turn_policy), _route_locality.guard_scope(_route_guard):
            return await _answer()

    # ------------------------------------------------------------------ #
    # POST /api/chat_stream
    # ------------------------------------------------------------------ #
    @router.post("/api/chat_stream")
    async def chat_stream(request: Request) -> StreamingResponse:
        require_api_token_scope(request, "chat")
        _mark_turn_start()   # P14-02 — the clock read at accumulate_token_usage
        body = None
        try:
            if request.headers.get("content-type", "").startswith("application/json"):
                try:
                    body = await request.json()
                except json.JSONDecodeError as e:
                    raise HTTPException(400, f"Invalid JSON: {e}")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(400, f"Request parsing error: {e}")

        _set_user_time_from_request(request)

        form_data = await request.form()
        message = form_data.get("message")
        session = form_data.get("session")
        attachments = form_data.get("attachments")
        use_web = form_data.get("use_web")
        use_research = form_data.get("use_research")
        time_filter = form_data.get("time_filter")
        preset_id = form_data.get("preset_id")
        # `P24-26`. An agent summoned from the composer's Agents menu.
        summoned_agent = str(form_data.get("agent") or (body or {}).get("agent") or "").strip()
        selected_endpoint_id = str(
            form_data.get("selected_endpoint_id")
            or (body or {}).get("selected_endpoint_id")
            or ""
        ).strip()
        # Issue #3229: API callers send JSON, not FormData.  Read from the
        # JSON body as fallback so callers who send {"allow_bash": true}
        # actually get bash enabled.
        allow_bash = form_data.get("allow_bash") or (body or {}).get("allow_bash")
        allow_web_search = form_data.get("allow_web_search") or (body or {}).get("allow_web_search")
        use_rag = form_data.get("use_rag")
        search_context = form_data.get("search_context")  # pre-fetched web search results (compare mode)
        # `B97`. Five fields, one rule. These read `.lower() == "true"` until
        # 2026-09-15 — the same spelling thirteen HTTP sites used and the same
        # one `routes/model_routes._truthy` had already stopped using, with
        # neither reachable from the other's callers. `request_truthy` widens
        # each of them to the eight words `.env.example` documents and narrows
        # none: our own composer sends the literal `'true'`/`'false'`, so what
        # changes is only the answer given to a hand-written `plan_mode=1`,
        # which used to mean *no* on a safety mode.
        compare_mode = request_flag(form_data.get("compare_mode"))
        incognito = request_flag(form_data.get("incognito"))
        plan_mode = request_flag(form_data.get("plan_mode") or (body or {}).get("plan_mode"))
        chat_mode = str(form_data.get("mode", "")).lower()  # 'chat' or 'agent'
        # The composer's reasoning effort (Auto, Low … Max); `ultrathink` in
        # the message runs this one turn at Max. `src/reasoning_effort.py`.
        _turn_reasoning_level = _reasoning_effort.turn_level(
            form_data.get("reasoning_effort") or (body or {}).get("reasoning_effort"),
            message,
        )
        tool_approval_id = (
            form_data.get("tool_approval_id")
            or (body or {}).get("tool_approval_id")
        )
        tool_approval_decision = (
            form_data.get("tool_approval_decision")
            or (body or {}).get("tool_approval_decision")
        )
        exact_tool_approval = None
        pending_tool_approval = None
        retired_tool_approval_taint = False
        external_untrusted_context_seen = False
        tool_approval_continuation = False
        # Workspace: confine the agent's file/shell tools to this folder.
        workspace, workspace_rejected = await _resolve_posted_workspace(
            request, form_data.get("workspace")
        )
        # Plan mode is a modifier on agent mode — it only makes sense with tools.
        if plan_mode:
            chat_mode = "agent"
        # An approved plan being EXECUTED: the frontend sends the checklist back
        # on each turn so we can pin it in context. This way a long plan on a
        # weak model survives history truncation — the agent can always re-read
        # the plan. Ignored while still proposing (plan_mode on). Capped so a
        # huge plan can't blow the prompt.
        approved_plan = ""
        if not plan_mode:
            approved_plan = (form_data.get("approved_plan") or "").strip()[:8192]
        # `B1374`. The skill a `/skill-name` invocation pinned to this message —
        # its name only; `build_chat_context` reads and frames its text.
        invoked_skill = str(form_data.get("skill") or "").strip()[:128] or None
        # Did the USER explicitly pick agent mode? (vs. us auto-escalating
        # below). Skill extraction should only learn from real agent sessions,
        # not chats we quietly promoted for a notes/calendar intent.
        user_requested_agent = (chat_mode == "agent")
        _search_enabled = web_search_enabled_for_turn(allow_web_search, use_web)
        _explicit_web_intent = False
        _explicit_browser_intent = False
        if isinstance(message, str):
            _msg_l = message.lower()
            _explicit_web_intent = bool(re.search(
                r"\b(search|look\s*up|lookup|google|browse|web|online|latest|current|today|news|weather|forecast|rate|exchange\s+rate)\b",
                _msg_l,
            ))
            _explicit_browser_intent = asks_for_the_browser(message)
        _allow_browser_for_web_turn = bool(
            _explicit_browser_intent
            or _explicit_web_intent
            or _search_enabled
        )
        # Intent auto-escalation: if the user is clearly asking the assistant
        # to create a todo, reminder, or calendar event, promote chat → agent
        # for this turn so the LLM has access to manage_notes / manage_calendar.
        # This is a LIGHT promotion — see the disabled_tools block below, which
        # withholds shell/code/file tools so the model doesn't try to `bash`
        # its way through a plain chat request (and fail, especially with the
        # shell disabled).
        _escalations: list[str] = []

        def _escalate(why: str) -> bool:
            return note_escalation(_escalations, why)

        auto_escalated = False
        _tool_intent = await asyncio.to_thread(_classify_tool_intent, message) if isinstance(message, str) else None
        _workspace_agent_intent = False
        # `P7-01`. Whether a workspace promotion was allowed to switch the shell
        # on. Tracked rather than assumed, because the two sites below used to
        # assume yes and overwrite an explicit `allow_bash=false` — see
        # `escalation_grants_shell`. Starts True because a turn that is never
        # promoted withholds nothing.
        _escalation_shell_granted = True
        if chat_mode == "chat" and _tool_intent and _tool_intent.needs_tools:
            chat_mode = "agent"
            auto_escalated = _escalate(
                f"{_tool_intent.category}: {_tool_intent.reason}")
            # `B2760`: the VM's screen goes with the Shell switch, so an ask
            # for the VM promotes the way an ask for a command does.
            _workspace_agent_intent = _tool_intent.category in {"shell", "workspace", "vm"}
            if _workspace_agent_intent:
                _escalation_shell_granted = escalation_grants_shell(allow_bash)
                if _escalation_shell_granted:
                    allow_bash = "true"
        elif chat_mode == "chat" and _search_enabled:
            chat_mode = "agent"
            auto_escalated = _escalate("web search is switched on for this chat")
        elif chat_mode == "chat" and _explicit_web_intent:
            chat_mode = "agent"
            auto_escalated = _escalate("the message asks for something on the web")
        # fx5-vision (`B1285`). An email or a document open beside the chat is
        # what "summarize this" means, and Chat mode is given neither — its
        # call has no tools and no document access. Measured on `0345288`
        # through this route: `active_email_uid` / `active_doc_id` in Chat mode
        # reached the model as nothing at all, in Agent mode as the reader's
        # header and preview / the document's text. The page promotes a turn
        # with a document open (`chat.js`) but not one with an email open, and
        # not in incognito; here both promote, and the person is told why.
        #
        # `B2140`. Only when the message calls on it. Promotion sends the
        # whole Agent request (tools, instructions, the open item), and a
        # document left open beside the chat promoted every turn, "hi"
        # included. The document's size is not known here, so words that may
        # mean "write into it" ("write a poem") still promote.
        from src.open_item_reference import calls_for_writing, refers_to_open_email, refers_to_open_item
        _said = message if isinstance(message, str) else ""
        _open_email_called = bool(str(form_data.get("active_email_uid", "") or "").strip()) and (
            refers_to_open_email(_said))
        _open_doc_called = bool(str(form_data.get("active_doc_id", "") or "").strip()) and (
            refers_to_open_item(_said) or calls_for_writing(_said))
        if chat_mode == "chat" and not tool_approval_id and (_open_email_called or _open_doc_called):
            chat_mode = "agent"
            auto_escalated = _escalate(
                "an email is open beside the chat"
                if _open_email_called
                else "a document is open beside the chat")
        active_doc_id = form_data.get("active_doc_id", "").strip()
        logger.info(f"[doc-inject] chat_mode={chat_mode}, active_doc_id={active_doc_id!r}")

        # Active email reader — when the user has an email open in the UI, the
        # frontend passes its uid/folder/account so "reply", "summarize this",
        # etc. resolve to the real email instead of the agent inventing a
        # fake markdown draft.
        active_email_uid = form_data.get("active_email_uid", "").strip()
        active_email_folder = form_data.get("active_email_folder", "INBOX").strip() or "INBOX"
        active_email_account = form_data.get("active_email_account", "").strip()
        # `B2153`. Per request, never process-wide: this dict is the one copy
        # the agent reads (`active_email=` below).
        active_email_ctx: Optional[Dict[str, str]] = None
        if active_email_uid:
            active_email_ctx = {
                "uid": active_email_uid,
                "folder": active_email_folder,
                "account": active_email_account,
            }
            # Try to enrich with subject + from so the agent's system prompt
            # block can quote them. Best-effort: a stale cache is fine, a
            # missing email just means we pass uid/folder/account only.
            try:
                from routes.email_routes import _read_cache_get, _read_cache_key
                _ck = _read_cache_key(active_email_account or None, active_email_folder, active_email_uid, owner=get_current_user(request))
                _cached_email = _read_cache_get(_ck)
                if _cached_email and isinstance(_cached_email, dict):
                    active_email_ctx["subject"] = str(_cached_email.get("subject") or "")
                    active_email_ctx["from"] = str(
                        _cached_email.get("from_address")
                        or _cached_email.get("from")
                        or _cached_email.get("from_name")
                        or ""
                    )
                    _body_preview = (_cached_email.get("body") or "")[:2000]
                    if _body_preview:
                        active_email_ctx["body_preview"] = _body_preview
            except Exception as _e:
                logger.debug(f"[email-inject] cache enrich skipped: {_e}")
            logger.info(
                "[email-inject] active_email uid=%s folder=%s account=%s subject=%r",
                active_email_uid, active_email_folder, active_email_account or "(default)",
                active_email_ctx.get("subject", ""),
            )

        try:
            # Attachment-only sends and approval controls may omit message text.
            _has_atts = (
                bool(body and isinstance(body.get("attachments"), list) and body["attachments"])
                or bool(form_data.get("attachments"))
            )
            message, session = coerce_message_and_session(
                body, message, session, session_manager,
                allow_empty=(_has_atts or bool(tool_approval_id)),
            )
            # Verify ownership AFTER coerce (which may resolve a default session)
            # but BEFORE loading. Prevents cross-user session hijack.
            # `B2562`: or someone its owner let send to it (a guest turn).
            _guest_turn = await asyncio.to_thread(_verify_sender, request, session)
            sess = session_manager.get_session(session)
            owner = effective_user(request)
            # `B2400`. The server decides what this turn keeps: from what is
            # stored about the chat, made stricter (never looser) by the
            # client's `incognito`. Every gate below reads `turn_policy`; the
            # old name keeps its meaning, "this turn keeps no history".
            turn_policy = _nobody.policy_of(incognito).stricter(
                await asyncio.to_thread(_nobody.session_policy, sess))
            if _guest_turn:
                await asyncio.to_thread(
                    _refuse_guest_turn, sess, owner, incognito=incognito,
                    attachments=_names_attachments(body, form_data.get("attachments")),
                    compare=compare_mode)
                turn_policy = turn_policy.stricter(_participants.GUEST)
            if agent_runs.is_active(session) and await asyncio.to_thread(_participants.shared_now, session):
                raise HTTPException(409, _participants.BUSY)
            # And while one is being prepared: its answer has not started, and
            # starting this one would stop it before it said a word.
            if (not compare_mode and not agent_runs.claim_turn(session)
                    and await asyncio.to_thread(_participants.shared_now, session)):
                raise HTTPException(409, _participants.BUSY)
            incognito = not turn_policy.keeps_history
            if tool_approval_id:
                _reject_delegated_tool_approval(request)
                _peek_outcome: dict = {}
                pending_tool_approval = tool_approval_store.peek(
                    tool_approval_id, owner=owner, session_id=session, outcome=_peek_outcome,
                )
                normalized_owner = str(owner or "").strip().casefold()
                if pending_tool_approval is None and _peek_outcome.get("reason") == "expired":
                    # `B561`. This person's own card, answered after its
                    # deadline: the one refusal they can act on (*Ask again*),
                    # which the neutral sentence below swallowed — the peek's
                    # purge removed the card before `consume` could say so.
                    raise HTTPException(409, approval_consume_message("expired"))
                if (
                    pending_tool_approval is None
                    or pending_tool_approval.owner != normalized_owner
                    or pending_tool_approval.session_id != str(session)
                ):
                    raise HTTPException(
                        409,
                        "This tool approval is invalid, expired, or belongs to another thread.",
                    )
                pending_taint = bool(
                    pending_tool_approval.external_untrusted_context_seen
                )
                external_untrusted_context_seen = (
                    external_untrusted_context_seen or pending_taint
                )
                decision = str(tool_approval_decision or "").strip().lower()
                # `B2672`: `approve_once` is a host fix's Approve, this action only.
                if decision not in {"approve", "approve_task", "approve_once", "deny"}:
                    raise HTTPException(400, "Invalid tool approval decision.")
                if plan_mode:
                    raise HTTPException(
                        409,
                        "Tool approvals cannot be consumed while plan mode is active.",
                    )
                # `P4-21`. Four different things produce `None` here and only
                # one of them is fixable by asking again. "Could not be
                # consumed" was the same sentence for a card that lapsed after
                # ten minutes, a card belonging to somebody else, an id that
                # never existed, and a decision value nothing recognises.
                _approval_outcome: dict = {}
                exact_tool_approval = tool_approval_store.consume(
                    tool_approval_id,
                    decision=decision,
                    owner=owner,
                    session_id=session,
                    outcome=_approval_outcome,
                )
                tool_approval_continuation = True
                if (
                    decision in {"approve", "approve_task", "approve_once"}
                    and exact_tool_approval is None
                ):
                    raise HTTPException(
                        409,
                        approval_consume_message(_approval_outcome.get("reason")),
                    )
                if not await asyncio.to_thread(  # `B1598`: a history row's write
                    _mark_tool_approval_resolved,
                    sess,
                    tool_approval_id,
                    decision,
                ):
                    logger.warning(
                        "Tool approval %s was consumed but its persisted card could not be marked resolved",
                        tool_approval_id,
                    )
                if decision == "deny":
                    return StreamingResponse(
                        _tool_approval_resolution_stream(decision),
                        media_type="text/event-stream",
                    )
                # Approval is a control-plane continuation, not a new user turn.
                # Reuse the sealed interrupted request only for internal context,
                # retrieval, and policy reconstruction; never persist or display it.
                message = pending_tool_approval.continuation_query
                # The sealed server record, not mutable composer state,
                # restores the original action workspace.
                workspace = pending_tool_approval.workspace or None
                workspace_rejected = None
                if pending_tool_approval.document_id:
                    active_doc_id = pending_tool_approval.document_id
                # Restore only the coarse request toggle needed by the exact
                # sealed action. Current privilege, global-disable, incognito,
                # compare, and tool-policy gates still run.
                if pending_tool_approval.tool_name == "bash":
                    allow_bash = "true"
                if pending_tool_approval.tool_name in WEB_TOOL_NAMES:
                    allow_web_search = "true"
                    _search_enabled = True
                chat_mode = "agent"
            else:
                # A normal user message supersedes the card that was waiting
                # in this thread. Retire its opaque grant, but preserve the
                # originating provenance for this turn so dismissing a card
                # cannot make the same model-requested action authoritative.
                retired_tool_approval_taint = tool_approval_store.retire_for_session(
                    owner=owner,
                    session_id=session,
                    **({"keep": True} if _passback.arriving(request) is not None else {}),   # `B3010`
                )
                external_untrusted_context_seen = (
                    external_untrusted_context_seen or retired_tool_approval_taint
                )
            def _settle_the_model():
                if _guest_turn:
                    # `B2562`. A guest turn runs on the chat's model as it is:
                    # it neither changes the owner's chat nor clears it.
                    return
                _reconcile_selected_route_from_request(request, sess, session, form_data, owner=owner)
                if _clear_orphaned_session_endpoint(sess, owner=owner):
                    raise HTTPException(400, "Selected model endpoint was removed. Pick another model in Settings.")
                # Issue #587: picker shows a model from the endpoint cache but
                # s.model never made it onto the DB row (first-send race after
                # endpoint setup, or a previous endpoint delete/recreate). Pull
                # the first cached model off the matching endpoint so the
                # upstream isn't called with model="" (which surfaces as a
                # generic 401/503).
                _recover_empty_session_model(sess, session, owner=owner)
                # `D-2026-10-07-02` §1: no model, or one nothing lists → a 4xx
                # that says why, never a silent default.
                _require_usable_model(request, sess, owner=owner)
            # `B1580`: each of the four reads the endpoints table or writes the
            # chat's row — one worker thread for all of them, not the event loop.
            await asyncio.to_thread(_settle_the_model)
            if (
                chat_mode == "chat"
                and isinstance(message, str)
                and (not _tool_intent or not _tool_intent.needs_tools)
                and _is_contextual_web_followup(message, sess)
            ):
                _tool_intent = ToolIntent(True, "web", "contextual web lookup follow-up")
                chat_mode = "agent"
                auto_escalated = _escalate(
                    f"{_tool_intent.category}: {_tool_intent.reason}")
                _workspace_agent_intent = False
            if isinstance(message, str) and _is_contextual_browser_followup(message, sess):
                _explicit_browser_intent = True
                if chat_mode == "chat":
                    chat_mode = "agent"
                    auto_escalated = _escalate(
                        "a follow-up to something already open in the browser")
                    _workspace_agent_intent = False
            if not workspace and isinstance(message, str):
                # `B986`: in the workstation when that is where this person's tools run.
                _auto_workspace, _ = await _resolve_message_path_workspace(request, message)
                if _auto_workspace:
                    workspace = _auto_workspace
                    chat_mode = "agent"
                    auto_escalated = _escalate(
                        f"the message names a path in {workspace}")
                    _workspace_agent_intent = True
                    _escalation_shell_granted = escalation_grants_shell(allow_bash)
                    if _escalation_shell_granted:
                        allow_bash = "true"
        except SessionNotFoundError as e:
            raise HTTPException(404, str(e))
        except (ValueError, ValidationError):
            raise HTTPException(400, "Invalid request parameters")

        # ------------------------------------------------------------------ #
        # Privilege gates that must fire BEFORE any LLM work / token spend.
        #   1. allowed_models — reject if session.model isn't in the user's
        #      configured allowlist (empty list = "no restriction").
        #   2. max_messages_per_day — count user-role ChatMessage rows owned
        #      by this user in the last UTC day; 429 if at/over the cap.
        # Admins always have full privileges via get_privileges (returns
        # ADMIN_PRIVILEGES wholesale) so this is a no-op for them.
        # Check for research_pending BEFORE mode persist overwrites it
        # An approval response resumes the sealed agent action.  Do not let
        # mutable form fields, or a stale research_pending session marker,
        # consume the one-use grant on the unrelated research path.
        do_research = (
            not tool_approval_continuation
            and request_flag(use_research)  # `B97`
        )
        # `B3010`. A message passed on is not the answer to Research's question.
        _arrived = _passback.arriving(request)
        read_the_mode = not do_research and not tool_approval_continuation and _arrived is None

        # `B1580`: the gates count today's messages and read the endpoints,
        # and the mode is a row — in a worker thread, not on the event loop.
        def _gate_and_read_the_mode():
            _enforce_chat_privileges(request, sess)
            # Ensure session has auth headers
            resolve_session_auth(sess, session, owner=effective_user(request))
            return get_session_mode(session) if read_the_mode else None

        if await asyncio.to_thread(_gate_and_read_the_mode) == 'research_pending':
            do_research = True
            logger.info(f"Session {session} in research_pending — auto-triggering research")

        att_ids = []
        if tool_approval_continuation:
            # Browser composer state is unrelated to the action that was
            # reviewed.  The original turn remains in session history.
            att_ids = []
        elif body and isinstance(body.get("attachments"), list):
            att_ids = [str(x) for x in body["attachments"]]
        elif attachments:
            try:
                att_ids = [str(x) for x in json.loads(attachments)]
            except Exception as e:
                logger.warning("Failed to parse attachments JSON, ignoring attachments", exc_info=e)

        image_generation_session = await asyncio.to_thread(  # `B1580`: reads the endpoints
            _is_image_generation_session, sess, owner=effective_user(request))
        no_memory = request_flag(form_data.get("no_memory"))  # `B97`
        if image_generation_session:
            no_memory = True
            use_rag = "false"
            search_context = None
        pre_context_tool_policy = build_effective_tool_policy(
            last_user_message=message,
        )
        allow_tool_preprocessing = not pre_context_tool_policy.block_all_tool_calls
        # `B1598`: the endpoint and fallback rows, read in a worker thread.
        foreground_policy = await asyncio.to_thread(
            resolve_foreground_model_policy,
            owner=owner,
            allowed_models=_allowed_models_for_request(request),
        )

        # `B2400`. Apollo spaces. A chat that works inside a space pinned to
        # local models (its Apollo chat, or a task's chat there) never sends
        # its words to a paid API: the pin is this turn's route guard, so the
        # chat's model, a fallback, a side job, a picture and an embedding are
        # all held to local models — read before the context is built, which
        # embeds the message to recall memory.
        # `B2416`: and a labeled chat's labels, the stricter of the two.
        _pinned_space, _route_guard = await asyncio.to_thread(
            _turn_route_guard, owner, session)
        # `B2418`. Before the message is kept: a labeled chat's model, asked of
        # its labels, so a notice or a refusal leaves the message in the
        # composer and nothing in the chat.
        if not tool_approval_continuation:
            await asyncio.to_thread(_refuse_for_route, _route_guard, sess.endpoint_url)

        # Build shared context (stream path uses enhanced_message for context preface).
        # `B2097`: inside a Nobody turn's scope, so an attachment read here
        # (a PDF, an office file, a photo's description) is not kept.
        with _nobody.turn_scope(turn_policy), _route_locality.guard_scope(_route_guard):   # `B2400`
            ctx = await build_chat_context(
                sess, request, chat_handler, chat_processor,
                message=message,
                session_id=session,
                preset_id=preset_id,
                att_ids=att_ids,
                use_web=use_web,
                use_rag=use_rag,
                time_filter=time_filter,
                incognito=incognito,
                no_memory=no_memory,
                search_context=search_context,
                compare_mode=compare_mode,
                webhook_manager=webhook_manager,
                use_enhanced_message=True,
                # Skills index only ships when the model can actually call
                # manage_skills (agent mode). In plain chat or incognito the
                # index would be useless / unwanted noise.
                agent_mode=(chat_mode == "agent"),
                allow_tool_preprocessing=allow_tool_preprocessing,
                defer_context_shaping=foreground_policy.enabled,
                continuation_context_message=(
                    pending_tool_approval.continuation_query
                    if exact_tool_approval
                    and pending_tool_approval
                    and pending_tool_approval.continuation_query
                    else None
                ),
                persist_user_message=not tool_approval_continuation,
                invoked_skill=invoked_skill,   # `B1374`
                # The workstation project this turn runs in, kept on the
                # person's message so a code block in the reply opens there
                # and in no other project (`src/code_from_chat.py`).
                project=(workspace if workspace and _works_in_workstation(request) else None),
                # `B1736`. A fresh message may be reacted to; a continuation after
                # an approval card answers a message the model already saw.
                offer_reactions=not tool_approval_continuation,
                # `B2562`. A guest's message says who sent it; named only
                # then, so a stand-in for this call that predates it still fits.
                **({"author_id": _participants.account_id_of(owner)} if _guest_turn else {}),
            )
        _reactions_on = (
            not tool_approval_continuation and not incognito
            and _message_reactions.wanted(ctx.uprefs, compare_mode=compare_mode)
        )

        _research_flags = {"do": do_research}  # Mutable container for generator scope

        # Query active document — prefer explicit ID from frontend, fall back to session lookup
        # `B1223`. The active document is looked up off the event loop: on it,
        # a held SQLite write lock (a document save, a run finishing) stalled
        # every other request for as long as this waited.
        def _find_active_doc():
            active_doc = None
            _doc_db = SessionLocal()
            try:
                if active_doc_id:
                    logger.info(f"[doc-inject] active_doc_id from frontend: {active_doc_id}")
                    # Scope to the caller's documents. The session and in-memory
                    # fallbacks below are already owner/session-bound; this
                    # explicit-id path looked up by id alone, so a user could
                    # inject another user's document by passing its id.
                    _doc_q = _doc_db.query(DBDocument).filter(DBDocument.id == active_doc_id)
                    active_doc = _owner_session_filter(_doc_q, ctx.user).first()
                    if active_doc:
                        doc_session = active_doc.session_id
                        doc_owner = getattr(active_doc, "owner", None)
                        if doc_owner and ctx.user and doc_owner != ctx.user:
                            logger.warning(
                                "[doc-inject] ignoring active_doc_id %s owned by another user",
                                active_doc_id,
                            )
                            active_doc = None
                        else:
                            # NOTE: previously dropped the doc when doc.session_id
                            # != current chat session — but that broke the common
                            # case of "open an email draft from one chat, ask a
                            # different chat to write into it". The frontend only
                            # sends active_doc_id for docs currently visible in
                            # the UI, and we already owner-checked above, so trust
                            # the explicit signal. We just log the mismatch and
                            # re-bind the doc to the current session so future
                            # turns find it via the session-fallback path too.
                            if doc_session and doc_session != session:
                                logger.info(
                                    "[doc-inject] cross-session active_doc_id %s (was session %s, now %s) — accepting and rebinding",
                                    active_doc_id, doc_session, session,
                                )
                                try:
                                    active_doc.session_id = session
                                    _doc_db.commit()
                                except Exception as _e:
                                    _doc_db.rollback()
                                    logger.warning(f"[doc-inject] session rebind failed: {_e}")
                            logger.info(f"[doc-inject] found by ID: title={active_doc.title!r}, lang={active_doc.language!r}, is_active={active_doc.is_active}, content_len={len(active_doc.current_content or '')}")
                    else:
                        logger.warning(f"[doc-inject] NOT FOUND by ID {active_doc_id}")
                if not active_doc:
                    _email_doc_q = _doc_db.query(DBDocument).filter(
                        DBDocument.session_id == session,
                        DBDocument.is_active == True,
                        DBDocument.language == "email",
                    )
                    active_doc = _owner_session_filter(_email_doc_q, ctx.user).order_by(DBDocument.updated_at.desc()).first()
                    if active_doc:
                        logger.info(f"[doc-inject] found email draft by session fallback: title={active_doc.title!r}")
                if not active_doc:
                    _session_doc_q = _doc_db.query(DBDocument).filter(
                        DBDocument.session_id == session,
                        DBDocument.is_active == True
                    )
                    active_doc = _owner_session_filter(_session_doc_q, ctx.user).order_by(DBDocument.updated_at.desc()).first()
                    if active_doc:
                        logger.info(f"[doc-inject] found by session fallback: title={active_doc.title!r}")
                # Last resort: the document the agent itself just created/edited
                # (tracked in-memory by the tool layer). This rescues docs that
                # got orphaned from their session (session_id NULL) — otherwise
                # neither lookup above can associate them with this conversation,
                # so the agent never sees what it just wrote. Guarded so we never
                # leak a doc that belongs to a DIFFERENT session.
                if not active_doc:
                    try:
                        from src.agent_tools.document_tools import get_active_document
                        _mem_id = get_active_document()
                        if _mem_id:
                            _mem_q = _doc_db.query(DBDocument).filter(DBDocument.id == _mem_id)
                            cand = _owner_session_filter(_mem_q, ctx.user).first()
                            if cand and (not cand.session_id or cand.session_id == session):
                                active_doc = cand
                                logger.info(f"[doc-inject] found by in-memory active id: title={active_doc.title!r} (session_id={cand.session_id!r})")
                    except Exception as _e:
                        logger.debug(f"[doc-inject] in-memory fallback failed: {_e}")
                if not active_doc:
                    logger.info(f"[doc-inject] no active doc for session {session}")
                if active_doc:
                    _doc_db.expunge(active_doc)
            except Exception as e:
                logger.warning(f"Failed to query active document: {e}")
            finally:
                _doc_db.close()
            return active_doc

        active_doc = await asyncio.to_thread(_find_active_doc)

        # Build disabled-tools set from frontend toggles + user privileges.
        #
        # `B1399` / `D-2026-10-17-02` §2. Every contribution below names **why**,
        # through `RouteWithholds`, whose `because` is positional and required.
        # This block composed a plain `set` across sixteen `update()` calls, and
        # `stream_agent_loop` tagged the whole result `WITHHELD_BY_CALLER` — one
        # bucket holding a neutral starting set *and* every deliberate privacy
        # restriction here. That is why `caller` could not be liftable, and why
        # `#6020`'s `pantheon-qwen3` notes clamp had quietly become dead code.
        #
        # The attribution has to be **exhaustive** or it is worse than nothing: a
        # deliberate set that is forgotten lands in `caller`, which is liftable
        # now. `tests/test_a_route_says_why_it_withheld.py` reads this function
        # and fails on a bare `set()`/`update()`/`add()` denylist, so a
        # seventeenth restriction cannot arrive unattributed.
        _withholds = RouteWithholds()
        # B70. Minting is admin-only, so every owner-keyed check below answers
        # "admin" for a token. Cap it at the non-admin policy instead;
        # `stream_agent_loop` repeats this from `delegated_credential` so the
        # cap holds even for a caller that does not come through this route.
        # The fleet is an Apollo lead's team. Only the scheduler's run of a
        # lead gets it (`src/agents/runtime.py`, from its own plan), so a chat
        # turn never offers it.
        _withholds.deny({"fleet"}, WITHHELD_BY_POLICY)
        _delegated_credential = is_delegated_credential(request)
        if _delegated_credential:
            # A cap on what a minted token may do: a privilege decision, and
            # `FORBIDDEN.md` Part 2 holds it.
            _withholds.deny(delegated_credential_blocked_tools(), WITHHELD_BY_PRIVILEGE)
        # `B2760`. The Shell switch says no to commands nobody sees; a person who
        # asks for this job in the VM has said yes to its screen, in words, for
        # this turn — and Chat mode sends that switch as off without showing
        # it. So their ask keeps `computer`, and gives back no shell. Read from
        # what they typed, never from what a page or a model wrote. An admin's
        # switches, their privileges and the approval gate still decide.
        from src import vm_request as _vmr
        _asked_for = ({"computer"} if isinstance(message, str) and await asyncio.to_thread(
            _vmr.asked_for_this_turn, session, owner, message) else set())
        # `B3044`. What this chat's own switches, and this route's guess at what a message
        # needs, take away is the person's to give (`WITHHELD_BY_SWITCH`): a call to it asks
        # them. `nobody_to_ask`, below, for a turn without someone who may give it.
        # Only disable bash when the caller *explicitly* set it to a falsy
        # value. When unset (None), defer to per-user privilege checks below.
        # Web search is per-turn opt-in: either the chat pre-search setting
        # (`use_web=true`) or agent web toggle (`allow_web_search=true`) must
        # explicitly enable it.
        # flag-spelling: `B97` holds this one. Every other HTTP field in this
        # route moved to `request_truthy`, which reads `1`/`yes`/`on` as yes;
        # here that would turn `allow_bash=1` from *shell denied* into *shell
        # granted* for any caller already sending it. Widening a gate is not the
        # same act as honouring an intent, and this gate governs the container
        # shell and the host shell together (`P17-11`). Same hold, and the same
        # reason, as the nine environment switches `B91` could not move: each
        # of those carries its reason at its own line too.
        if allow_bash is not None and str(allow_bash).lower() != "true":
            # `P17-11`. One switch, two places. The chat's "enable shell" toggle
            # governs the container shell and the host shell together, because a
            # second control for "may the agent run commands" is a second thing
            # to forget to turn off (`Law 14`). The host one is the more
            # consequential of the two, so it must never be the one still on.
            # `P20-04`: the workstation's desktop has a terminal one click away,
            # so `computer` is a way to run commands too and goes with them.
            # `P27-07`: a command with vault logins in it is a command too.
            # `python` is an unsandboxed subprocess: `os.system` and
            # `subprocess.run` are commands, so it goes with the shell too.
            # `B2327`: `debug` runs the person's program and evaluates code in
            # it, so it is a way to run commands as well.
            _withholds.deny({"bash", "host_shell", "computer", "shell_with_login", "python",
                             "debug"} - _asked_for,
                            WITHHELD_BY_SWITCH)
        _explicit_web_intent = _explicit_web_intent or bool(_tool_intent and _tool_intent.category == "web")
        if is_web_search_explicitly_denied(allow_web_search) or not _search_enabled:
            _withholds.deny(WEB_TOOL_NAMES, WITHHELD_BY_SWITCH)
        if _explicit_web_intent:
            # A direct lookup/search request should not drift into personal
            # tools or shell fallbacks. It can only use web_search/web_fetch
            # when the request's explicit web setting enabled them.
            # `computer` (`P20-04`): a desktop with a browser on it is the
            # drift this list exists to stop, one tool wider.
            # `B3044`: what works on a machine is asked for if the message needed it after all.
            _withholds.deny({
                "bash", "host_shell", "python", "computer", "shell_with_login",
                "debug",              # `B2327`: runs the program, so a shell too
                # `P16-20`: a network check is the same drift one tool wider.
                "network",
                # `B2595`: the linked Prometheus is not the web either.
                "telemetry",
                # host and infra are decided below after the privacy holds.
            } - _asked_for, WITHHELD_BY_LEFT_OUT)
            _withholds.deny({
                "search_chats", "read_chat", "manage_skills", "use_skill",
                "manage_memory",
                "read_file", "write_file", "edit_file",
                "create_document", "edit_document", "update_document",
                "send_email", "reply_to_email",
                "manage_notes", "manage_calendar", "manage_tasks",
                "manage_workflows",   # `B1878`
                "api_call",
                "apollo",             # Apollo's tasks and notebook are personal
                "fleet",              # so is an Apollo lead's team
            }, WITHHELD_BY_POLICY)
            # Apollo. In the person's own Apollo chat a goal is how work
            # starts, and a goal about the web ("find the latest prices",
            # "search for a venue today") is still a goal. This list took
            # `apollo` away on exactly those words, so Apollo was told to make
            # a task and handed nothing to make it with (the owner's test,
            # 2026-11-25: goals that never became one). It stays in reach
            # there; every other name above is still withheld.
            # (Never for a minted token: its cap on `apollo` is a privilege's.)
            if not incognito and turn_policy.cross_chat_tools and not summoned_agent and ctx.user and not _delegated_credential:
                def _apollo_chat_off_the_loop():
                    from src.apollo.frame import apollo_session_for
                    _wdb = SessionLocal()
                    try:
                        return apollo_session_for(_wdb, ctx.user, session) is not None
                    finally:
                        _wdb.close()
                try:
                    if await asyncio.to_thread(_apollo_chat_off_the_loop):
                        _withholds.allow("apollo")
                except Exception as _apollo_err:   # unread: the list stands as it was
                    logger.warning("Apollo chat unread for a web turn: %s", _apollo_err)
            # Composition, not a clamp: this branch denied the web tools above
            # and takes them back out when the chat's own setting enabled them.
            # `RouteWithholds.allow` is for exactly this and does not consult
            # `LIFTABLE_REASONS`, because nothing here is later than anything
            # else — that rule is about a clamp reaching a decision already made.
            if _search_enabled:
                _withholds.allow(WEB_TOOL_NAMES)
            else:
                _withholds.deny(WEB_TOOL_NAMES, WITHHELD_BY_SWITCH)
        elif _search_enabled:
            _withholds.allow(WEB_TOOL_NAMES)

        # Nobody/incognito mode: deny tools that would expose the user's
        # persistent memory, past chats, or other identity-linked data.
        # `B2400`: each group by the flag of the turn's policy it means.
        if not (turn_policy.shared_memory_read and turn_policy.shared_memory_write):
            _withholds.deny({
                "manage_memory",      # persistent memory store
            }, WITHHELD_BY_POLICY)
        if not turn_policy.skill_learning:
            _withholds.deny({
                "manage_skills",      # skill presets tied to user
                "use_skill",          # the same, read (`B1737`)
            }, WITHHELD_BY_POLICY)
        _labeled_apollo_chat = False
        if not turn_policy.cross_chat_tools:
            _withholds.deny({
                "search_chats",       # past chat history
                "read_chat",          # a past chat, read through (`B1621`)
                "apollo",             # Apollo's notebook and what it knows
                "fleet",              # an Apollo lead's team
                "create_session",
                "list_sessions",
                "manage_session",
                "send_to_session",
                "chat_with_model",
            }, WITHHELD_BY_POLICY)
            # `B2429`. The person's own Apollo chat once it carries labels: it
            # keeps Apollo's reach (its tool, its fleet, the chat readers),
            # held to those labels by the run's scope; it still writes into
            # no other chat. Never in Nobody, a summoned agent's turn or for a
            # minted token.
            if (turn_policy.seals_history and not incognito and not summoned_agent
                    and ctx.user and not _delegated_credential):
                def _labeled_apollo_off_the_loop():
                    from src.apollo.frame import apollo_session_for
                    _ldb = SessionLocal()
                    try:
                        return apollo_session_for(_ldb, ctx.user, session) is not None
                    finally:
                        _ldb.close()
                try:
                    _labeled_apollo_chat = await asyncio.to_thread(_labeled_apollo_off_the_loop)
                except Exception as _apollo_err:   # unread: the chat keeps to its labels' list
                    logger.warning("Apollo chat unread for a labeled turn: %s", _apollo_err)
                if _labeled_apollo_chat:
                    from src.apollo.label_scope import APOLLO_REACH
                    _withholds.allow(APOLLO_REACH)
        if incognito:
            # `B2097`. And every tool that writes into what Pantheon keeps for
            # them — documents, notes, calendar, tasks, todos, research, RAG,
            # the Gallery's editor — because Nobody keeps nothing; and every
            # tool that runs code, writes the workspace, acts outside Pantheon
            # or changes the install, because each leaves a trace too. Derived
            # from the effects register (`src/nobody_mode.withheld_writes`);
            # `generate_image` still runs, and keeps nothing.
            _withholds.deny(_nobody.withheld_writes(), WITHHELD_BY_POLICY)
        if _route_guard is not None and not _route_guard.external_tools:
            # `B2427`. A chat whose labels keep it inside Pantheon: no web, no
            # email, no tool that acts outside (the agent loop withholds the
            # MCP servers the person added).
            _withholds.deny(_nobody.withheld_external(), WITHHELD_BY_POLICY)

        # Active email reader open → strip the tools that let the agent drift
        # away from the visible email or skip review. The only allowed compose
        # path is ui_control open_email_reply, which opens the same draft editor
        # as the Reply button with the generated body pre-filled. This prevents
        # the model from falling back to direct SMTP when it botches a draft
        # call, and prevents fake email-shaped documents.
        if active_email_ctx and active_email_ctx.get("uid"):
            _withholds.deny({
                "create_document",
                "send_email",
                "reply_to_email",
                "mcp__email__send_email",
                "mcp__email__reply_to_email",
            }, WITHHELD_BY_POLICY)

        # Enforce per-user privileges. `B530`: each switch is read through
        # `resolve_privilege`, the one rule for a key the map does not answer.
        # They were `_privs.get(key, True)` — harmless while the manager's map
        # holds every declared key, and a silent grant the day anything hands
        # this a map it did not build (a role overlay, a cached partial map, a
        # test double): `can_use_bash` is declared off. For the same reason an
        # empty map is resolved too, to the registry, and not skipped as one
        # that grants everything.
        _privs = None
        _user = ctx.user
        _runs_for = RunsFor(_user)
        if _user and hasattr(request.app.state, 'auth_manager') and request.app.state.auth_manager:
            # `B531`: a 503 that says why, rather than a 500 or a grant.
            from src.auth_helpers import privileges_or_refuse
            _privs = privileges_or_refuse(request.app.state.auth_manager, _user)
        if _privs is not None:
            from src.auth_helpers import resolve_privilege as _resolve
            if not _resolve(_privs, "can_use_bash"):
                # `P20-03`. `can_use_bash` is about a shell on this machine;
                # when this person's shell and files run in their workstation,
                # `can_use_workstation` is the grant that governs them.
                from src.agent_tools.workstation_tools import lifted_tools as _ws_lifted
                _withholds.deny({"bash", "python", "read_file", "write_file"} - _ws_lifted(_user),
                                WITHHELD_BY_PRIVILEGE)
            if not _resolve(_privs, "can_use_browser"):
                _withholds.deny(_BROWSER_MCP_TOOLS, WITHHELD_BY_PRIVILEGE)
            if not _resolve(_privs, "can_use_documents"):
                # `B995`. `manage_documents` joined these when it opened to
                # non-admins: before, the non-admin blocklist withheld it from
                # everyone this switch is shown for, so a person with the
                # document editor switched off would otherwise have had their
                # agent filing and deleting what the library's own write routes
                # refuse them (`require_privilege("can_use_documents")`).
                _withholds.deny({"create_document", "edit_document", "update_document",
                                 "suggest_document", "manage_documents"}, WITHHELD_BY_PRIVILEGE)
            if not _resolve(_privs, "can_generate_images"):
                _withholds.deny("generate_image", WITHHELD_BY_PRIVILEGE)
            if not _resolve(_privs, "can_manage_memory"):
                _withholds.deny({"manage_memory", "manage_skills"}, WITHHELD_BY_PRIVILEGE)
            if not _resolve(_privs, "can_use_research"):
                _research_flags["do"] = False
            if not _resolve(_privs, "can_use_agent"):
                _effective_mode = 'chat'
                chat_mode = 'chat'
        # Global admin disabled tools
        from src.settings import get_setting
        _global_disabled = get_setting("disabled_tools", [])
        if _global_disabled and isinstance(_global_disabled, list):
            # A capability an admin switched off install-wide, which is what
            # `WITHHELD_BY_FEATURE` names (`H05`).
            _withholds.deny(_global_disabled, WITHHELD_BY_FEATURE)

        # Light auto-escalation: the user is in chat mode and just expressed a
        # notes/calendar/email intent. Grant the relevant managers but withhold
        # the heavy "do things on the computer" tools — otherwise the model
        # tries to shell out for a request that never needed it, then fails
        # (and looks broken when the shell is disabled).
        # `P4-18`. One answer to "what did the promotion take away", named
        # rather than counted, and computed where a test can ask it.
        _escalation_withheld = escalation_withholds(
            promoted=auto_escalated,
            workspace_intent=_workspace_agent_intent,
            allow_browser=_allow_browser_for_web_turn,
            browser_tools=_BROWSER_MCP_TOOLS,
            shell_granted=_escalation_shell_granted,
        )
        # What the light promotion deliberately did not grant. A decision this
        # route made, so no later clamp may hand back the shell a promotion
        # withheld on purpose; the person may (`B3044`).
        _escalation_withheld = [n for n in _escalation_withheld if n not in _asked_for]   # `B2760`
        _withholds.deny([n for n in _escalation_withheld if n in SHELL_SWITCH], WITHHELD_BY_LEFT_OUT)
        _withholds.deny([n for n in _escalation_withheld if n not in SHELL_SWITCH], WITHHELD_BY_POLICY)
        # `P4-18`. Built once, here, where both halves are known: the reasons
        # the six promotion sites recorded and the tools the promotion took
        # away. Streamed below and saved with the message, so a reloaded thread
        # can still say why it is an agent thread.
        _auto_escalation_payload = {
            "type": "auto_escalated",
            "reasons": list(_escalations),
            "withheld": list(_escalation_withheld),
        }

        # Disable document tools in compare sessions — they break the pane UI
        if sess.name and sess.name.startswith("[CMP]"):
            _withholds.deny({"create_document", "edit_document", "update_document"},
                            WITHHELD_BY_POLICY)

        # Compare mode: disable tools based on compare type
        if compare_mode:
            _compare_strip = {
                "create_document", "edit_document", "update_document",
                "chat_with_model", "create_session", "list_sessions",
                "send_to_session",
                "pipeline", "manage_session", "manage_memory", "list_models",
                "generate_image", "ui_control",
            }
            _withholds.deny(_compare_strip, WITHHELD_BY_POLICY)
            # In chat mode compare, disable ALL agent tools (no bash, python, file ops).
            # `manage_tasks` here is the exact name `#6020`'s notes clamp lifts,
            # and it is the reason this attribution had to come before `caller`
            # became liftable (`B1399`): in `caller` the clamp would re-enable it
            # in a mode whose own comment says to disable everything.
            if chat_mode == 'chat':
                _withholds.deny({"bash", "python", "read_file", "write_file", "web_search",
                                 "web_fetch", "search_chats", "read_chat", "manage_tasks"},
                                WITHHELD_BY_POLICY)

        # Plan mode: investigate read-only, propose a plan, don't mutate. Block
        # every tool not on the read-only allowlist. (stream_agent_loop enforces
        # this again + filters MCP to read-only tools, so this is
        # belt-and-suspenders.)
        if plan_mode:
            from src.tool_security import plan_mode_disabled_tools
            _withholds.deny(plan_mode_disabled_tools(), WITHHELD_BY_PLAN_MODE)

        if _explicit_web_intent:
            # "Look up my Network" and "current uptime of <saved name>"
            # refer to local material. Keep the rest of the web restrictions.
            # Check names only after the privacy, account and tool gates.
            from src import infra_intent
            _local = False
            if (isinstance(message, str) and owner and not _explicit_browser_intent
                    and not (incognito or plan_mode or summoned_agent or _delegated_credential)
                    and turn_policy.cross_chat_tools and not pre_context_tool_policy.block_all_tool_calls
                    and "infra" not in _withholds.names()):
                _local = infra_intent.local_lookup(message)
                if not _local and infra_intent.local_lookup(message, matched=True):
                    from src.agent_loop import _standing_withholds
                    from src.infra_words import named_in

                    def _named_inventory_entry():
                        return "infra" not in _standing_withholds(owner).names() and bool(named_in(owner, message))

                    try:
                        _local = await asyncio.to_thread(_named_inventory_entry)
                    except Exception:
                        logger.debug("inventory lookup unavailable for this turn")
            if not _local:
                _withholds.deny({"host", "infra"}, WITHHELD_BY_LEFT_OUT)

        tool_policy = build_effective_tool_policy(
            disabled_tools=_withholds.names(),
            last_user_message=message,
        )
        # `P24-26`. A summoned agent narrows the turn to its kit and its
        # effects table (`src/agents/summon.py`); refused in a sentence before
        # anything streams.
        _summoned = None
        if summoned_agent:
            from src.agents.summon import SummonRefused, summon as _summon

            def _summon_off_the_loop():   # `B1223`: its reads, off the event loop
                _sdb = SessionLocal()
                try:
                    return _summon(_user, summoned_agent, mode=chat_mode or "chat", db=_sdb)
                finally:
                    _sdb.close()
            try:
                if summoned_agent.startswith("project:"):
                    # `B2324`. A project's own agent, read from its Markdown in
                    # the workstation: it narrows the turn's tools and keeps
                    # the turn's approvals (`src/code_agents.py`).
                    from src import code_agents as _code_agents
                    _summoned = await _code_agents.summon(
                        _user, workspace, summoned_agent, mode=chat_mode or "chat")
                else:
                    _summoned = await asyncio.to_thread(_summon_off_the_loop)
            except SummonRefused as _refused:
                raise HTTPException(400, _refused.sentence)
            tool_policy = _summoned.policy(tool_policy)
        # Apollo spaces. A chat that works inside a space pinned to local
        # models (its Apollo chat, or a task's chat there) never sends a turn
        # to a paid API: refused before anything leaves, whoever is summoned.
        # `B2400`: a Nobody turn in a pinned space is held to it too (it used
        # to skip this). The pin was read before the context was built, and
        # is the turn's route guard there; here the chat's model, as it
        # stands now that any summoned agent is settled, is held to it.
        # `B2418`: so is a labeled chat's, to its labels: a cloud provider not
        # yet named to the owner answers with the notice, and nothing is sent.
        await asyncio.to_thread(_refuse_for_route, _route_guard, sess.endpoint_url)
        if _pinned_space:
            from src.apollo import spaces as _spaces

            from src.apollo.errors import ApolloRefused as _Refused
            try:
                await asyncio.to_thread(_spaces.require_local, _pinned_space, sess.endpoint_url)
            except _Refused as _no:
                raise HTTPException(_no.status, _no.sentence)
        # Apollo. A turn in the person's own Apollo chat carries Apollo's
        # character and what it is holding for them (rules, open tasks, open
        # loops), read off the loop. Nobody keeps nothing and reads nothing
        # personal, and a summoned agent's brief is the turn's own frame.
        _apollo_frame = []
        if (turn_policy.cross_chat_tools or _labeled_apollo_chat) and not _summoned and _user:
            from src.apollo import frame as _apollo

            def _apollo_off_the_loop():
                _adb = SessionLocal()
                try:
                    return _apollo.frame_messages(_adb, _user, session)
                finally:
                    _adb.close()
            try:
                _apollo_frame = await asyncio.to_thread(_apollo_off_the_loop)
            except Exception as _apollo_err:   # a frame is help, never a gate
                logger.warning("Apollo frame skipped: %s", _apollo_err)
                _apollo_frame = []
        if _arrived is not None:
            # `B3010`. Said to an agent, passed on to here: Apollo hears whom
            # they said it to and what they had said there.
            _arrived.message_id = (getattr(getattr(ctx, "user_message", None), "metadata", None) or {}).get("_db_id")
            from src.prompt_security import own_context_message as _own_words
            _apollo_frame = [*_apollo_frame, _own_words("Where their newest message came from", _arrived.story)]
        # The owner's Code run, 2026-12-12: a chat whose agent holds plan
        # cards (`src/boards/plans.py`) keeps `board` in reach on every turn,
        # the workspace's coding turns included, and is told which cards.
        _held_cards = []
        if not _summoned and _user and session:
            from src.boards import plans as _plans

            def _held_off_the_loop():
                _hdb = SessionLocal()
                try:
                    return _plans.held_in_chat(_hdb, _user, session)
                finally:
                    _hdb.close()
            try:
                _held_cards = await asyncio.to_thread(_held_off_the_loop)
            except Exception as _held_err:   # help, never a gate
                logger.info("Held board cards skipped: %s", _held_err)
                _held_cards = []
        # `B1399`. The names the **policy layer** added on top are the policy's,
        # not the caller's — a guide-only turn disables every tool in the
        # product — so `finish` attributes them and keeps the route's own
        # reasons. What comes out is a `TurnToolAccess` the loop uses as it
        # stands, rather than a bare set it re-tags `caller`.
        if _delegated_credential or _guest_turn or compare_mode:
            _withholds.nobody_to_ask()
        disabled_tools = _withholds.finish(tool_policy.all_disabled_names())
        research_blocked_by_policy = bool(
            tool_policy.blocks("trigger_research")
            or tool_policy.blocks("manage_research")
        )
        # `B2097`: a research run keeps its report and its findings, so a
        # Nobody turn never starts one (the browser turns research off when
        # Nobody comes on; this holds for a request that sends both).
        effective_do_research = bool(
            do_research and _research_flags["do"] and not research_blocked_by_policy
            and turn_policy.library
        )

        # Persist session mode after policy/privilege gates so blocked research
        # turns remain ordinary chat/agent streams and saved messages.
        _effective_mode = 'research' if effective_do_research else (chat_mode or 'chat')
        if _effective_mode in ('agent', 'research', 'chat') and _arrived is None:   # `B3010`: the chat's own mode stands
            # `B1223`: a write, so off the event loop — on it, a held lock
            # stalled every request while this waited.
            await asyncio.to_thread(set_session_mode, session, _effective_mode)

        # `B3010`. A message typed to an agent may be for Apollo. Its words say
        # whether to ask at all; who it is for is settled at the head of the
        # stream (`_safe_stream`), before the agent reads it.
        _door = None
        if (isinstance(message, str) and _user and turn_policy.keeps_history
                and request_is_a_person(request) and not request_flag(form_data.get("by_page"))
                and not (tool_approval_continuation or compare_mode or _guest_turn
                         or _arrived is not None or _passback.stays(request) or invoked_skill
                         or effective_do_research or image_generation_session)
                and _passback.may_be_for_apollo(message)):
            _door = await asyncio.to_thread(
                _door_off_the_loop, request, _user, message, session=session,
                agent_id=_summoned.agent_id if _summoned else "", name=_summoned.name if _summoned else "",
                surface=str(form_data.get("surface") or ""),
                message_id=(getattr(getattr(ctx, "user_message", None), "metadata", None) or {}).get("_db_id"),
                how={"door": "turn", **{k: form_data.get(k) for k in _passback.SWITCHES if form_data.get(k)},
                     **({"attachments": json.dumps(att_ids)} if att_ids else {})})
        # `B14`. Decided here, once, and read twice: `agent_runs.start` gates the
        # steer route on it, and the stream announces it so the composer can stop
        # guessing. Everything it depends on is settled by this line — `chat_mode`
        # took its last value above, `effective_do_research` two lines up, and the
        # image check reads the model `build_chat_context` already normalised.
        _turn_is_steerable = _stream_is_steerable(
            chat_mode=chat_mode,
            is_image_session=lambda: _is_image_generation_session(sess, owner=_user),
            do_research=bool(effective_do_research),
            compare_mode=compare_mode,
        )

        timeline = None

        async def stream_with_save() -> AsyncGenerator[str, None]:
            # _effective_mode is read-only here; closure captures it from
            # the outer scope. (Was `nonlocal` but never reassigned.)
            research_sources = None
            web_sources = ctx.web_sources

            # Register active stream for partial-save safety net
            _active_streams[session] = {"status": "streaming", "partial": "", "query": message, "is_research": effective_do_research, "mode": _effective_mode}
            # `B3010`. Whom a word typed while this runs is said to, and with
            # which switches on.
            _active_streams[session].update(
                agent_id=_summoned.agent_id if _summoned else "", agent=_summoned.name if _summoned else "",
                surface=str(form_data.get("surface") or ""),
                how={k: form_data.get(k) for k in _passback.SWITCHES if form_data.get(k)})

            # `B14`. First event on every stream, before any conditional yield,
            # because the composer has already drawn the steer bar by the time
            # this POST goes out and the sooner it is corrected the shorter the
            # wrong state lasts. `agent_runs.subscribe` replays a run's buffer
            # from the start, so a reconnect through `/api/chat/resume` re-learns
            # this too rather than inheriting the last turn's answer.
            #
            # The client could not work this out for itself, and its existing
            # guess is wrong in both directions. Research: `research_pending`
            # auto-triggers research on the NEXT message (above, ~:1424) while
            # `chat.js` clears the research toggle at send (~:2947), so the
            # composer says "not research" for a turn that is. Auto-escalation:
            # a chat-mode turn promoted to agent IS steerable, and the composer
            # still says "chat", so the bar is withheld from a run that would
            # have taken the steer. Image sessions and compare panes it never
            # knew about at all.
            offer = {"type": "stream_steerable", "steerable": bool(_turn_is_steerable)}
            if timeline and timeline.run_id:
                offer["diagnostic_run_id"] = timeline.run_id
            yield f"data: {json.dumps(offer)}\n\n"

            # `B1507`. The person's row id, for the bubble the composer drew.
            # Only the reply got one (`message_saved`), so deleting a turn
            # before a reload named the reply alone and the person's message
            # stayed — on the page after the next reload, and in the prompt.
            # Read here, not when the context was built: a compaction there
            # rewrites every row and gives this message its new id.
            _user_row = getattr(ctx, "user_message", None)
            _user_row_id = ((getattr(_user_row, "metadata", None) or {}).get("_db_id")
                            if _user_row is not None else None)
            if _user_row_id:
                _saved_ev = {'type': 'user_message_saved', 'id': _user_row_id}
                _turn_project = (getattr(_user_row, "metadata", None) or {}).get("workstation_project")
                if _turn_project:
                    _saved_ev['project'] = _turn_project
                yield f"data: {json.dumps(_saved_ev)}\n\n"

            # `B3011`. Who has the message, before the first word about it.
            _crossed = _arrived.note() if _arrived is not None else _door.note if _door is not None else None
            if _crossed:
                yield f"data: {json.dumps(_crossed)}\n\n"

            # The client sent a workspace the server refused to bind (deleted
            # folder, file path, sensitive dir, filesystem root). Tell it up
            # front so the UI can clear the pill instead of displaying a
            # confinement that is not actually in effect.
            if workspace_rejected:
                _rejected = {'path': workspace_rejected}
                if _works_in_workstation(request):
                    # `B968`: what the composer says when it clears the pill.
                    _rejected['message'] = WORKSTATION_WORKSPACE_GONE.format(path=workspace_rejected)
                yield f"data: {json.dumps({'type': 'workspace_rejected', 'data': _rejected})}\n\n"

            if ctx.preprocessed.attachment_meta:
                yield f"data: {json.dumps({'type': 'attachments', 'data': ctx.preprocessed.attachment_meta})}\n\n"

            # Announce any docs auto-created during preprocess (e.g. fillable
            # PDF → editable markdown) so the editor pane switches to them
            # before the model starts streaming.
            for _opened in ctx.auto_opened_docs:
                yield (
                    f'data: {json.dumps({"type": "doc_update", **_opened})}\n\n'
                )

            for _frame in rag_frames(ctx):
                yield _frame

            for _frame in web_frames(ctx, web_sources):   # `B492`
                yield _frame

            # Emit which memories were injected into context (captured before stream)
            if ctx.used_memories:
                yield f"data: {json.dumps({'type': 'memories_used', 'data': ctx.used_memories})}\n\n"

            # `P4-18`. The turn was typed in chat mode and answered in agent
            # mode, and until now that happened in silence — in both directions.
            # The reader saw an agent thread they did not ask for, and when the
            # model could not do something because a tool had been withheld,
            # nothing said a tool had been withheld.
            if auto_escalated:
                yield f"data: {json.dumps(_auto_escalation_payload)}\n\n"

            # Run research as a background task (survives page refresh)
            if effective_do_research:
                _r_ep, _r_model, _r_headers = _resolve_research_endpoint(sess)
                _auth_keys = list(_r_headers.keys()) if _r_headers else []
                logger.info(f"Research endpoint resolved: model={_r_model}, endpoint={redact_url(_r_ep)}, auth_keys={_auth_keys}, sess_headers_keys={list(sess.headers.keys()) if isinstance(sess.headers, dict) else type(sess.headers)}")

                # Clarification round: only for very short/vague queries on first research message.
                # Skip in compare mode — each pane is a fresh session, so every one would
                # ask clarifying questions and the user would have to answer each pane
                # separately, breaking the parallel comparison.
                _prior_json = research_handler._get_session_json(session)
                _history_len = len(sess.history) if hasattr(sess, 'history') else 0
                _is_first_research = not _prior_json and _history_len <= 2 and not compare_mode

                if _is_first_research:
                    logger.info(f"First research message — asking clarifying questions for: {message[:60]}")
                    yield f'data: {json.dumps({"type": "model_info", "model": sess.model, "suffix": "Research"})}\n\n'
                    # Set DB mode to research_pending so the NEXT message auto-triggers research
                    set_session_mode(session, "research_pending")
                    ctx.messages.insert(0, {"role": "system", "content":
                        "The user wants to start deep web research. Before searching, ask 2-3 brief "
                        "clarifying questions to understand exactly what they want to know. For example: "
                        "what aspects matter most, are they comparing to something, what's their context "
                        "(moving, traveling, curiosity). Be conversational. Keep it short."
                    })
                    if foreground_policy.enabled:
                        getattr(ctx, "route_messages", ctx.messages).insert(0, dict(ctx.messages[0]))
                    _skip_research = True
                else:
                    _skip_research = False

                if not _skip_research:
                    # Phase 2: Start actual research
                    def _on_research_done(_sid, _result, _sources, _findings):
                        """Persist research to DB when background task finishes."""
                        if incognito:
                            return
                        try:
                            _s = session_manager.get_session(_sid)
                            if not _s:
                                logger.warning(f"Session {_sid} expired before research completed")
                                return
                            _md = {"research": True, "model": _s.model}
                            if _sources:
                                _md["research_sources"] = _sources
                            if _findings:
                                _md["research_findings"] = _findings
                            _clean_res, _md = clean_thinking_for_save(_result, _md)
                            _s.add_message(ChatMessage("assistant", _clean_res, metadata=_md))
                            session_manager.save_sessions()
                            logger.info(f"Research result persisted to DB for session {_sid}")
                        except Exception as _e:
                            logger.error(f"Failed to persist research to DB: {_e}")

                    # Check for prior research to continue from
                    _prior_report = ""
                    _prior_findings = None
                    _prior_urls = None
                    _prior_evidence = None
                    _prior_json = research_handler._get_session_json(session)
                    if _prior_json:
                        _prior_report = _prior_json.get("raw_report", "")
                        _prior_findings = _prior_json.get("raw_findings")
                        _src_urls = {s.get("url", "") for s in (_prior_json.get("sources") or []) if s.get("url")}
                        # `DR-1`. The follow-up keeps the last run's evidence
                        # ledger, and never re-reads a page it holds claims from.
                        _ev = _prior_json.get("evidence")
                        if isinstance(_ev, list) and _ev:
                            _prior_evidence = [e for e in _ev if isinstance(e, dict)]
                            _src_urls |= {e.get("url", "") for e in _prior_evidence if e.get("url")}
                        _prior_urls = _src_urls if _src_urls else None
                        if _prior_report:
                            logger.info(f"Continuing research for session {session} with {len(_src_urls)} prior URLs")

                    # Synthesize conversation into a focused research query
                    _research_query = await research_handler.synthesize_query(
                        sess, message, _r_ep, _r_model, _r_headers,
                    )
                    logger.info(f"Research query: {_research_query[:120]}")

                    research_handler.start_research(
                        session, _research_query, _r_ep, _r_model,
                        llm_headers=_r_headers,
                        prior_report=_prior_report,
                        prior_findings=_prior_findings,
                        prior_urls=_prior_urls,
                        prior_evidence=_prior_evidence,
                        on_complete=_on_research_done,
                        owner=_user,
                    )

                    _heartbeat_counter = 0
                    _last_progress = {}
                    _sent_avg = False
                    while True:
                        status = research_handler.get_status(session)
                        if not status or status["status"] != "running":
                            break
                        progress = status.get("progress", {})
                        if progress and progress != _last_progress:
                            _last_progress = progress
                            if not _sent_avg:
                                _sent_avg = True
                                progress = dict(progress)
                                progress["started_at"] = status.get("started_at")
                                avg = status.get("avg_duration")
                                if avg:
                                    progress["avg_duration"] = avg
                            yield f"data: {json.dumps({'type': 'research_progress', 'data': progress})}\n\n"
                            _heartbeat_counter = 0
                        else:
                            _heartbeat_counter += 1
                            yield f": heartbeat {_heartbeat_counter}\n\n"
                        await asyncio.sleep(1.0)

                    research_sources = research_handler.get_sources(session)
                    if research_sources:
                        yield f"data: {json.dumps({'type': 'research_sources', 'data': research_sources})}\n\n"

                    research_findings = research_handler.get_raw_findings(session)
                    if research_findings:
                        yield f"data: {json.dumps({'type': 'research_findings', 'data': research_findings})}\n\n"

                    # Signal frontend to fetch and render the research result
                    yield f"data: {json.dumps({'type': 'research_done', 'data': {'session_id': session}})}\n\n"
                    yield "data: [DONE]\n\n"
                    research_handler.clear_result(session)
                    _stream_set(session, status="done")
                    _active_streams.pop(session, None)
                    return

            context_source = (
                getattr(ctx, "route_messages", ctx.messages)
                if foreground_policy.enabled
                else ctx.messages
            )
            messages = (
                list(context_source)
                if tool_approval_continuation
                else _ensure_current_request_is_latest_user(context_source, message, incognito=not turn_policy.log_user_text)
            )
            if _held_cards:
                from src.prompt_security import own_context_message as _own_context
                messages = _plans.with_note(messages, _own_context(
                    "Board cards this chat holds", _plans.held_note(_held_cards)))
            if _door is not None and _door.line:
                from src.boards.plans import with_note as _with_note
                from src.prompt_security import turn_note_message as _turn_note
                messages = _with_note(messages, _turn_note(_door.line))   # `B3010`

            # Auto-compact notification
            if ctx.was_compacted:
                yield _compacted_event(ctx.context_length, _ctx_shaping(ctx, "compact"))
            # `P4-13`. No longer suppressed by compaction. The two steps are
            # sequential, not alternative — compaction summarises the older half
            # and the trim then cuts what still does not fit — and the saved
            # metrics have always carried the trim figures on a compacted turn,
            # so suppressing the event left the live stream saying less than the
            # reload of the same turn.
            if ctx.context_trimmed:
                # `B1572`: through the builder the agent loop's trim uses, with
                # what it left out that the person relies on.
                yield "data: " + json.dumps(trimmed_frame(
                    ctx.context_length, _ctx_shaping(ctx, "trim"),
                    getattr(ctx, "context_trim_left_out", None))) + "\n\n"

            full_response = ""
            thinking_response = ""
            _round_thinking: list = []   # `P23-04` (CHAT-M-21): per agent round
            # `B1247` (fx2-chat): each round's words, and the rows the
            # browser was shown, kept for a reply the person stops.
            _round_said: list = []
            _shown_rows: list = []
            last_metrics = None

            # Foreground Chat and Agent requests share one explicit owner-aware
            # policy. Strict mode is the default; legacy values are unrelated.
            _foreground_policy = foreground_policy
            _foreground_candidates = build_foreground_model_candidates(
                sess.endpoint_url,
                sess.model,
                sess.headers,
                owner=_user,
                policy=_foreground_policy,
            )
            _foreground_route_descriptors = build_foreground_route_descriptors(
                sess.endpoint_url,
                sess.model,
                sess.headers,
                owner=_user,
                policy=_foreground_policy,
                selected_endpoint_id=selected_endpoint_id,
            )
            _chat_request_factory = None
            _selected_context_length = getattr(ctx, "context_length", 0)
            _chat_request_state = {
                "context_lengths": {0: _selected_context_length},
                "requests": {0: messages},
                "trim_stats": {},
            }
            # `P2-13`, as on `/api/chat`.
            _explicit_params = getattr(ctx.preset, "explicit_params", frozenset())
            if _foreground_policy.enabled:
                _chat_request_factory, _chat_request_state = _chat_candidate_request_factory(
                    messages,
                    _selected_context_length,
                    session=sess,
                    owner=_user,
                    temperature=ctx.preset.temperature,
                    explicit_params=_explicit_params,
                    max_tokens=ctx.preset.max_tokens,
                    # `B1566`: a fallback that does not hear is sent each
                    # recording in words, and its card says which.
                    heard=_heard_recordings(ctx),
                    transcribe=_fallback_transcriber(chat_handler, _user),
                )

            # Send model name early so the frontend can show it during streaming
            _model_suffix = "Research" if effective_do_research else None
            _selected_route = _foreground_route_descriptors[0]
            _model_info = {
                "type": "model_info",
                "model": sess.model,
                "endpoint_id": _selected_route.get("endpoint_id"),
                "endpoint_label": _selected_route.get("endpoint_label"),
                "locality": _selected_route.get("locality"),   # `B2420`
            }
            if _model_suffix:
                _model_info["suffix"] = _model_suffix
            if ctx.preset.character_name:
                _model_info["character_name"] = ctx.preset.character_name
            yield f'data: {json.dumps(_model_info)}\n\n'

            _terminal_saved = False
            _terminal_saved_id = None   # `B1031`: the reply the terminal saved
            _terminal_notes = []        # and the notes it was saved with
            if _is_image_generation_session(sess, owner=_user):
                from src.settings import get_setting
                if tool_policy.blocks("generate_image"):
                    _blocked_msg = tool_policy.reason_for("generate_image")
                    yield f'data: {json.dumps({"delta": _blocked_msg})}\n\n'
                    yield "data: [DONE]\n\n"
                    _active_streams.pop(session, None)
                    return
                if not get_setting("image_gen_enabled", True):
                    yield f'data: {json.dumps({"delta": "Image generation is disabled by the administrator."})}\n\n'
                    yield "data: [DONE]\n\n"
                    _active_streams.pop(session, None)
                    return
                from src.ai_interaction import do_edit_image, do_generate_image
                _user_msg = message or ""
                _image_upload = _first_image_attachment(chat_handler, att_ids, owner=_user)
                _image_tool_name = "edit_image" if _image_upload else "generate_image"
                if _image_upload and tool_policy.blocks("edit_image"):
                    # `B1814`: an attached picture is edited as `edit_image`,
                    # and a switch an admin turned off is off here too (`H05`).
                    # Asked after `generate_image`, which still gates both.
                    yield f'data: {json.dumps({"delta": tool_policy.reason_for("edit_image")})}\n\n'
                    yield "data: [DONE]\n\n"
                    _active_streams.pop(session, None)
                    return
                # `P4-11`. This path never enters the agent loop — the whole
                # interaction is one call — so its round is 1 and stays 1. It is
                # stated rather than omitted so the card carries the same badge
                # every other tool card in the thread does.
                yield f'data: {json.dumps({"type": "tool_start", "tool": _image_tool_name, "command": _user_msg[:100], "round": 1})}\n\n'
                yield ": heartbeat\n\n"
                _progress_queue: asyncio.Queue = asyncio.Queue()

                async def _image_progress_callback(progress: Dict[str, Any]):
                    try:
                        _progress_queue.put_nowait(progress)
                    except Exception:
                        # `P3-17`: a percentage on a progress bar. The image
                        # itself is not in this queue, and blocking the
                        # generation to deliver a tick nobody will see by the
                        # time it arrives is the worse trade.
                        pass

                if _image_upload:
                    _img_task = asyncio.create_task(do_edit_image(
                        _user_msg,
                        _image_upload.get("path", ""),
                        model_spec=sess.model,
                        session_id=session,
                        owner=_user,
                        size="1024x1024",
                        progress_callback=_image_progress_callback,
                    ))
                else:
                    _img_task = asyncio.create_task(do_generate_image(f"{_user_msg}\n{sess.model}\n512x512", session, owner=_user))
                _img_started = time.time()
                _img_tick = 0
                while not _img_task.done():
                    try:
                        _progress = await asyncio.wait_for(_progress_queue.get(), timeout=2.0)
                    except asyncio.TimeoutError:
                        _progress = None
                    _img_tick += 1
                    _elapsed = int(time.time() - _img_started)
                    _label = "Editing image" if _image_upload else "Generating image"
                    yield ": image generation still running\n\n"
                    _progress_data = {"type": "tool_progress", "tool": _image_tool_name, "round": 1, "message": f"{_label}… {_elapsed}s", "elapsed": _elapsed, "tick": _img_tick}
                    if isinstance(_progress, dict) and _progress.get("total"):
                        _step = int(_progress.get("step") or 0)
                        _total = int(_progress.get("total") or 0)
                        _percent = _progress.get("percent")
                        _progress_data.update({
                            "step": _step,
                            "total": _total,
                            "percent": _percent,
                            "message": f"{_label}… {_step}/{_total}",
                        })
                    yield f'data: {json.dumps(_progress_data)}\n\n'
                _img_result = await _img_task
                _img_output = _img_result.get("results", _img_result.get("error", ""))
                # `B686`: `status` on both the streamed event and the record below it.
                # The image path is the third pair of writers for this shape and
                # was the one nobody had followed out.
                _img_status = "error" if "error" in _img_result else "ok"
                _img_tool_data = {"type": "tool_output", "tool": _image_tool_name, "command": _user_msg[:100], "round": 1, "output": _img_output, "exit_code": 0 if "error" not in _img_result else 1, "status": _img_status}
                for _k in ("image_url", "image_id", "image_prompt", "image_model", "image_size", "image_quality"):
                    if _k in _img_result:
                        _img_tool_data[_k] = _img_result[_k]
                if _image_upload:
                    _img_tool_data["source_image"] = {
                        "id": _image_upload.get("id"),
                        "name": _image_upload.get("name") or _image_upload.get("original_name"),
                    }
                yield f'data: {json.dumps(_img_tool_data)}\n\n'
                if _img_result.get("image_url"):
                    _img_event = {"type": "generated_image", "url": _img_result.get("image_url")}
                    for _k in ("image_url", "image_id", "image_prompt", "image_model", "image_size", "image_quality"):
                        if _img_result.get(_k):
                            _img_event[_k] = _img_result[_k]
                    yield f'data: {json.dumps(_img_event)}\n\n'
                _desc = _img_result.get("results", _img_result.get("error", "Image generation complete"))
                full_response = _desc
                yield f'data: {json.dumps({"delta": _desc})}\n\n'
                # Save to session history
                if not incognito:
                    _ev = {"round": 1, "tool": _image_tool_name, "command": _user_msg[:100], "output": _img_output, "exit_code": 0 if "error" not in _img_result else 1, "status": _img_status}
                    for _ek in ("image_url", "image_id", "image_prompt", "image_model", "image_size", "image_quality"):
                        if _img_result.get(_ek):
                            _ev[_ek] = _img_result[_ek]
                    if _image_upload:
                        _ev["source_image_id"] = _image_upload.get("id")
                        _ev["source_image_name"] = _image_upload.get("name") or _image_upload.get("original_name")
                    sess.add_message(ChatMessage("assistant", full_response, metadata={"tool_events": [_ev], "model": sess.model}))
                    session_manager.save_sessions()
                yield f'data: {json.dumps({"type": "metrics", "data": {"total_time": 0}})}\n\n'
                yield "data: [DONE]\n\n"
                _active_streams.pop(session, None)
                return
            elif chat_mode == "chat":
                _chat_start = time.time()
                _answered_by = None  # set if the selected model failed and a fallback answered
                _fallback_chain = None  # `P4-05`: every candidate tried, with its status
                _requested_model = sess.model
                _actual_model = None
                _requested_route = _foreground_route_descriptors[0]
                _actual_route = _requested_route
                _actual_candidate_index = 0
                _chat_terminal_saved = False
                def _commit_chat_compaction(candidate_index: int) -> bool:
                    return apply_compaction_state(
                        sess,
                        _chat_request_state.get("compactions", {}).get(candidate_index),
                    )

                # ── Chat mode: call stream_llm directly, NO tools, NO document access ──
                try:
                    async for chunk in stream_llm_with_fallback(
                        _foreground_candidates,
                        messages,
                        # `B935`, as on `/api/chat` above: the selected model's
                        # temperature, held at 0.2 for `pantheon-qwen3` unless
                        # chosen; the factory sets each fallback's own.
                        temperature=pan_qwen_route_temperature(
                            ctx.preset.temperature, sess.model, _explicit_params),
                        # Respect the preset; 0/unset = let the server decide (no
                        # cap), matching agent mode. The old hard 4096 fallback
                        # truncated reasoning models mid-<think> — they'd burn the
                        # whole budget thinking and never emit the answer (seen in
                        # Compare on heavy generation prompts). `B934`: and the
                        # ceiling a person typed for local inference, on a local
                        # endpoint, as on `/api/chat` above.
                        max_tokens=local_door_max_tokens(ctx.preset.max_tokens,
                                                         sess.endpoint_url),
                        # `B1029`'s resend, as on `/api/chat` above.
                        max_tokens_floor=ctx.preset.max_tokens,
                        prompt_type=preset_id,
                        tools=None,
                        session_id=session,
                        # `P2-13`, as on `/api/chat` above.
                        explicit_params=_explicit_params,
                        fallback_statuses=_foreground_policy.eligible_statuses,
                        fallback_on_empty=_foreground_policy.fallback_on_empty,
                        candidate_request_factory=_chat_request_factory,
                        candidate_route_descriptors=_foreground_route_descriptors,
                    ):
                        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                            try:
                                data = json.loads(chunk[6:])
                                if "delta" in data:
                                    if _commit_chat_compaction(_actual_candidate_index):
                                        _compacted_length = _chat_request_state["context_lengths"].get(
                                            _actual_candidate_index,
                                            _selected_context_length,
                                        )
                                        yield _compacted_event(
                                            _compacted_length,
                                            _chat_request_state.get("compaction_stats", {}).get(
                                                _actual_candidate_index, {},
                                            ),
                                        )
                                    # Reasoning tokens arrive flagged thinking:true.
                                    # Forward them so the client can show a thinking
                                    # indicator, but don't fold them into the saved
                                    # reply (mirrors the rewrite path below).
                                    if data.get("thinking"):
                                        thinking_response += data["delta"]
                                    else:
                                        full_response += data["delta"]
                                        _stream_set(session, partial=full_response)
                                    yield chunk
                                elif data.get("type") == "fallback":
                                    # Selected model failed; a fallback answered.
                                    # Forward the notice and remember the real model.
                                    _answered_by = data.get("answered_by") or _answered_by
                                    _actual_model = _actual_model or _answered_by
                                    # `P4-05`. The chain of candidates and their
                                    # statuses. It was on the wire and read by
                                    # one line of a six-second toast; saving it
                                    # is what lets a reloaded reply still say
                                    # why it is answered by a model nobody
                                    # selected.
                                    _fallback_chain = {
                                        "selected_model": data.get("selected_model"),
                                        "answered_by": data.get("answered_by"),
                                        "failures": data.get("failures") or [],
                                    }
                                    _actual_candidate_index = data.get("candidate_index", 0)
                                    if not isinstance(_actual_candidate_index, int):
                                        _actual_candidate_index = 0
                                    if 0 <= _actual_candidate_index < len(_foreground_route_descriptors):
                                        _actual_route = _foreground_route_descriptors[_actual_candidate_index]
                                    if _commit_chat_compaction(_actual_candidate_index):
                                        _compacted_length = _chat_request_state["context_lengths"].get(
                                            _actual_candidate_index,
                                            _selected_context_length,
                                        )
                                        yield _compacted_event(
                                            _compacted_length,
                                            _chat_request_state.get("compaction_stats", {}).get(
                                                _actual_candidate_index, {},
                                            ),
                                        )
                                    data["selected_model"] = data.get("selected_model") or _requested_model
                                    yield f'data: {json.dumps(data)}\n\n'
                                    # `B1566`. A fallback that does not hear
                                    # answered: the card says what it was
                                    # given, live and on the saved message.
                                    _said_again = _say_what_the_answering_model_got(
                                        ctx, session,
                                        _chat_request_state.get("unheard", {}).get(_actual_candidate_index))
                                    if _said_again:
                                        yield f"data: {json.dumps({'type': 'attachments', 'data': _said_again})}\n\n"
                                elif data.get("type") == "model_actual":
                                    if _commit_chat_compaction(_actual_candidate_index):
                                        _compacted_length = _chat_request_state["context_lengths"].get(
                                            _actual_candidate_index,
                                            _selected_context_length,
                                        )
                                        yield _compacted_event(
                                            _compacted_length,
                                            _chat_request_state.get("compaction_stats", {}).get(
                                                _actual_candidate_index, {},
                                            ),
                                        )
                                    _actual_model = data.get("model") or _actual_model
                                    data["requested_model"] = _requested_model
                                    data["requested_endpoint_id"] = _requested_route.get("endpoint_id")
                                    data["requested_endpoint_label"] = _requested_route.get("endpoint_label")
                                    data["endpoint_id"] = _actual_route.get("endpoint_id")
                                    data["endpoint_label"] = _actual_route.get("endpoint_label")
                                    data["locality"] = _actual_route.get("locality")   # `B2420`
                                    yield f'data: {json.dumps(data)}\n\n'
                                elif data.get("type") == "usage":
                                    if _commit_chat_compaction(_actual_candidate_index):
                                        _compacted_length = _chat_request_state["context_lengths"].get(
                                            _actual_candidate_index,
                                            _selected_context_length,
                                        )
                                        yield _compacted_event(
                                            _compacted_length,
                                            _chat_request_state.get("compaction_stats", {}).get(
                                                _actual_candidate_index, {},
                                            ),
                                        )
                                    last_metrics = data.get("data", {})
                                    _reported_model = last_metrics.get("model")
                                    last_metrics["requested_model"] = _requested_model
                                    last_metrics["model"] = _reported_model or _actual_model or _answered_by or _requested_model
                                    last_metrics["requested_endpoint_id"] = _requested_route.get("endpoint_id")
                                    last_metrics["requested_endpoint_label"] = _requested_route.get("endpoint_label")
                                    last_metrics["endpoint_id"] = _actual_route.get("endpoint_id")
                                    last_metrics["endpoint_label"] = _actual_route.get("endpoint_label")
                                    last_metrics["locality"] = _actual_route.get("locality")   # `B2420`
                                    if isinstance(
                                        _actual_route.get("endpoint_cost_tracked"),
                                        bool,
                                    ):
                                        last_metrics["endpoint_cost_tracked"] = _actual_route.get(
                                            "endpoint_cost_tracked"
                                        )
                                    _actual_context_length = _chat_request_state["context_lengths"].get(
                                    _actual_candidate_index,
                                        _selected_context_length,
                                    )
                                    _apply_shaping_metrics(
                                        last_metrics,
                                        ctx,
                                        route_trim=_chat_request_state.get("trim_stats", {}).get(
                                            _actual_candidate_index, {},
                                        ),
                                        route_compaction=_chat_request_state.get(
                                            "compaction_stats", {},
                                        ).get(_actual_candidate_index, {}),
                                    )
                                    if _actual_context_length and last_metrics.get("input_tokens"):
                                        pct = min(round((last_metrics["input_tokens"] / _actual_context_length) * 100, 1), 100.0)
                                        last_metrics["context_percent"] = pct
                                        last_metrics["context_length"] = _actual_context_length
                                    # The frontend reads `tokens_per_second`; the raw usage event
                                    # carries the backend's true gen speed as `gen_tps` (llama.cpp
                                    # timings). Map it through so this direct-chat path shows real
                                    # t/s instead of "n/a" → falling back to a bare token count.
                                    if last_metrics.get("gen_tps") and not last_metrics.get("tokens_per_second"):
                                        last_metrics["tokens_per_second"] = last_metrics["gen_tps"]
                                        last_metrics["tps_source"] = "backend"
                                    # Wall-clock response time for the stats popup ("Time").
                                    last_metrics.setdefault("response_time", round(time.time() - _chat_start, 2))
                                    yield f'data: {json.dumps({"type": "metrics", "data": last_metrics})}\n\n'
                            except json.JSONDecodeError:
                                yield chunk
                        elif chunk.startswith("event: error"):
                            logger.warning(f"Stream error for {sess.model} on {sess.endpoint_url}: {chunk!r}")
                            if (
                                not _chat_terminal_saved
                                and (full_response.strip() or thinking_response.strip())
                            ):
                                _failure_status = _stream_failure_status(chunk)
                                _failure_message = (
                                    f"Model request failed (HTTP {_failure_status})"
                                    if _failure_status is not None
                                    else "Model request failed"
                                )
                                _terminal_content = full_response.strip()
                                _failure_note = f"[Response stopped: {_failure_message}]"
                                _terminal_content = (
                                    f"{_terminal_content}\n\n{_failure_note}"
                                    if _terminal_content
                                    else _failure_note
                                )
                                _had_terminal_usage = bool(last_metrics)
                                _terminal_metrics = dict(last_metrics or {})
                                if not _had_terminal_usage:
                                    _actual_request_messages = _chat_request_state["requests"].get(
                                        _actual_candidate_index,
                                        messages,
                                    )
                                    _actual_context_length = _chat_request_state["context_lengths"].get(
                                        _actual_candidate_index,
                                        _selected_context_length,
                                    )
                                    _estimated_input = estimate_tokens(_actual_request_messages)
                                    _estimated_output = max(
                                        len(full_response + thinking_response) // 4,
                                        0,
                                    )
                                    _terminal_metrics.update({
                                        "input_tokens": _estimated_input,
                                        "output_tokens": _estimated_output,
                                        "total_tokens": _estimated_input + _estimated_output,
                                        "usage_source": "estimated",
                                        "response_time": round(time.time() - _chat_start, 2),
                                        "context_length": _actual_context_length,
                                        "context_percent": (
                                            min(
                                                round(
                                                    (_estimated_input / _actual_context_length) * 100,
                                                    1,
                                                ),
                                                100.0,
                                            )
                                            if _actual_context_length
                                            else 0
                                        ),
                                    })
                                _terminal_metrics.update({
                                    "failed": True,
                                    "failure": {
                                        "status": _failure_status,
                                        "message": _failure_message,
                                    },
                                    "model": _actual_model or _answered_by or _requested_model,
                                    "requested_model": _requested_model,
                                    "endpoint_id": _actual_route.get("endpoint_id"),
                                    "endpoint_label": _actual_route.get("endpoint_label"),
                                    "locality": _actual_route.get("locality"),   # `B2420`
                                    "requested_endpoint_id": _requested_route.get("endpoint_id"),
                                    "requested_endpoint_label": _requested_route.get("endpoint_label"),
                                })
                                if isinstance(
                                    _actual_route.get("endpoint_cost_tracked"),
                                    bool,
                                ):
                                    _terminal_metrics["endpoint_cost_tracked"] = _actual_route.get(
                                        "endpoint_cost_tracked"
                                    )
                                if thinking_response.strip():
                                    _terminal_metrics["thinking"] = thinking_response.strip()
                                _commit_chat_compaction(_actual_candidate_index)
                                _saved_id = save_assistant_response(
                                    sess,
                                    session_manager,
                                    session,
                                    _terminal_content,
                                    _terminal_metrics,
                                    character_name=ctx.preset.character_name,
                                    incognito=incognito,
                                )
                                # `B1618`: the counters are written off the loop.
                                await asyncio.to_thread(accumulate_token_usage, session, _terminal_metrics, outcome="error")
                                _chat_terminal_saved = True
                                _stream_set(session, status="error")
                                if _saved_id:
                                    yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                                yield f'data: {json.dumps({"type": "chat_terminal", "data": _terminal_metrics})}\n\n'
                            elif not _chat_terminal_saved and not incognito:
                                # `B1200` (fx-chat). It failed before saying
                                # anything, and nothing was saved: live it is
                                # one sentence and *Retry*, and a reload showed
                                # the person's message alone. Saved now as a
                                # reply with no words that says it failed — the
                                # status, never the provider's text (as above) —
                                # which the reload draws as the live stream did
                                # and the model's replay leaves out
                                # (`is_unanswered_reply`). Incognito keeps its
                                # replay in memory, so it is not given one.
                                _failure_status = _stream_failure_status(chunk)
                                _unanswered = {
                                    "failed": True,
                                    "failure": {
                                        "status": _failure_status,
                                        "message": (
                                            f"Model request failed (HTTP {_failure_status})"
                                            if _failure_status is not None
                                            else "Model request failed"
                                        ),
                                    },
                                    "model": _actual_model or _answered_by or _requested_model,
                                    "requested_model": _requested_model,
                                    "endpoint_id": _actual_route.get("endpoint_id"),
                                    "endpoint_label": _actual_route.get("endpoint_label"),
                                    "locality": _actual_route.get("locality"),   # `B2420`
                                    "requested_endpoint_id": _requested_route.get("endpoint_id"),
                                    "requested_endpoint_label": _requested_route.get("endpoint_label"),
                                }
                                _saved_id = save_assistant_response(
                                    sess, session_manager, session, "", _unanswered,
                                    character_name=ctx.preset.character_name,
                                    incognito=incognito,
                                )
                                _chat_terminal_saved = True
                                _stream_set(session, status="error")
                                if _saved_id:
                                    yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                            yield chunk
                        elif chunk.startswith("event: "):
                            yield chunk
                        elif chunk == "data: [DONE]\n\n":
                            if _chat_terminal_saved:
                                # Some providers append DONE after a terminal
                                # error.  The failed partial is already saved;
                                # never re-save/post-process it as a success or
                                # advertise successful completion to the client.
                                continue
                            # Generate fallback metrics if LLM didn't send usage
                            if not last_metrics and full_response:
                                _elapsed = time.time() - _chat_start
                                _est_out = len(full_response) // 4
                                _tps = round(_est_out / _elapsed, 2) if _elapsed > 0 else 0
                                _actual_context_length = _chat_request_state["context_lengths"].get(
                                    _actual_candidate_index,
                                    _selected_context_length,
                                )
                                _actual_request_messages = _chat_request_state["requests"].get(
                                    _actual_candidate_index,
                                    messages,
                                )
                                _est_in = estimate_tokens(_actual_request_messages)
                                _ctx_pct = min(round((_est_in / _actual_context_length) * 100, 1), 100.0) if _actual_context_length else 0
                                last_metrics = {
                                    "response_time": round(_elapsed, 2),
                                    "input_tokens": _est_in,
                                    "output_tokens": _est_out,
                                    "tokens_per_second": _tps,
                                    "request_context_tokens": _est_in,
                                    "context_percent": _ctx_pct,
                                    "context_length": _actual_context_length,
                                    "model": _actual_model or _answered_by or _requested_model,
                                    "requested_model": _requested_model,
                                    "requested_endpoint_id": _requested_route.get("endpoint_id"),
                                    "requested_endpoint_label": _requested_route.get("endpoint_label"),
                                    "endpoint_id": _actual_route.get("endpoint_id"),
                                    "endpoint_label": _actual_route.get("endpoint_label"),
                                    "locality": _actual_route.get("locality"),   # `B2420`
                                    "usage_source": "estimated",
                                }
                                if isinstance(
                                    _actual_route.get("endpoint_cost_tracked"),
                                    bool,
                                ):
                                    last_metrics["endpoint_cost_tracked"] = _actual_route.get(
                                        "endpoint_cost_tracked"
                                    )
                                # `P4-13`. The third place a Chat turn's metrics
                                # are built, reached when a provider sends no
                                # usage event at all, and the one that carried
                                # neither the trim figures nor the compaction
                                # ones — so exactly the turns with the least
                                # provider detail also lost the shaping report
                                # this route had already measured.
                                _apply_shaping_metrics(
                                    last_metrics,
                                    ctx,
                                    route_trim=_chat_request_state.get("trim_stats", {}).get(
                                        _actual_candidate_index, {},
                                    ),
                                    route_compaction=_chat_request_state.get(
                                        "compaction_stats", {},
                                    ).get(_actual_candidate_index, {}),
                                )
                                yield f'data: {json.dumps({"type": "metrics", "data": last_metrics})}\n\n'
                            if full_response:
                                _commit_chat_compaction(_actual_candidate_index)
                                # `B1650`. A memory the answering candidate's
                                # trim left out (a fallback chain trims at
                                # request time, after the turn named its
                                # memories) is not kept as used, and the pill
                                # is drawn without it.
                                _sent = memories_sent(ctx.used_memories, (_chat_request_state.get(
                                    "trim_stats", {}).get(_actual_candidate_index) or {}).get(
                                    "memories_left_out"))
                                if _sent != (ctx.used_memories or []):
                                    ctx.used_memories = _sent
                                    yield f"data: {json.dumps({'type': 'memories_used', 'data': _sent})}\n\n"
                                _metrics_to_save = dict(last_metrics or {})
                                if not _metrics_to_save.get("thinking"):
                                    _metrics_to_save.update(_thinking_record(thinking_response))
                                _saved_id = save_assistant_response(
                                    sess, session_manager, session, full_response, _metrics_to_save,
                                    character_name=ctx.preset.character_name,
                                    web_sources=web_sources,
                                    rag_sources=ctx.rag_sources,
                                    research_sources=research_sources,
                                    used_memories=ctx.used_memories,
                                    fallback_chain=_fallback_chain,
                                    auto_escalation=_auto_escalation_payload if auto_escalated else None,
                                    do_research=effective_do_research,
                                    incognito=incognito,
                                    agent_notes=[_crossed] if _crossed else None,   # `B3011`
                                )
                                if _saved_id:
                                    yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                                await run_post_response_tasks(   # `B1618`: awaited, its counting off the loop
                                    sess, session_manager, session, message, full_response,
                                    _metrics_to_save, ctx.uprefs, memory_manager, memory_vector, webhook_manager,
                                    incognito=incognito, compare_mode=compare_mode,
                                    character_name=ctx.preset.character_name,
                                    owner=_user,
                                    allow_background_extraction=(
                                        not tool_policy.block_all_tool_calls
                                        and not tool_approval_continuation
                                        and not _guest_turn   # `B2562`
                                        and not _runs_for.ended()
                                    ),
                                )
                            _stream_set(session, status="done")
                            yield chunk
                except (asyncio.CancelledError, GeneratorExit):
                    # Reasoning alone is kept too, as an agent turn's is (`B1247`).
                    if (full_response or thinking_response.strip()) and not incognito:
                        logger.info("Client disconnected mid-stream (chat mode) for session %s, saving partial (%d chars)", session, len(full_response))
                        _stopped_content, _stopped_md = clean_thinking_for_save(
                            full_response,
                            {
                                "stopped": True,
                                "model": _actual_model or _answered_by or _requested_model,
                                "requested_model": _requested_model,
                                "endpoint_id": _actual_route.get("endpoint_id"),
                                "endpoint_label": _actual_route.get("endpoint_label"),
                                "locality": _actual_route.get("locality"),   # `B2420`
                                "requested_endpoint_id": _requested_route.get("endpoint_id"),
                                "requested_endpoint_label": _requested_route.get("endpoint_label"),
                            },
                        )
                        # `P23-04` (CHAT-M-16). A stopped reply keeps the
                        # reasoning it showed, and the chat still gets a name:
                        # naming ran only on `[DONE]`, so a chat stopped on its
                        # first turn was "scripted-demo 3:29:34 AM" for ever.
                        if not _stopped_md.get("thinking"):
                            _stopped_md.update(_thinking_record(thinking_response))
                        sess.add_message(ChatMessage("assistant", _stopped_content, metadata=_stopped_md))
                        session_manager.save_sessions()
                        if not compare_mode and needs_auto_name(getattr(sess, "name", "")):
                            _spawn_bg(auto_name_session(session_manager, sess), owner=getattr(sess, "owner", None))
                    raise
                finally:
                    _active_streams.pop(session, None)
            else:
                # ── Agent mode: full agent loop with tools ──
                _agent_rounds = 0
                _agent_tool_calls = 0
                _reply_saved = False
                _answered_by = None  # set if the selected model failed and a fallback answered
                _fallback_chain = None  # `P4-05`: every candidate tried, with its status
                # `B915`: the notes the turn draws beside its reply, kept for the save.
                from src.agent_stops import AgentNotes, merge_runs
                _agent_notes = AgentNotes()
                if _crossed:
                    _agent_notes.observe(_crossed)   # `B3011`
                # `B939`. The student's own record, kept for the save. A turn the
                # teacher answered was saved from the teacher's record alone —
                # the last `metrics` the route saw — so a reload drew the
                # teacher's rounds and none of the student's, under a reply whose
                # text was both. It is saved as one reply of two runs now, the
                # student's rounds and then the teacher's (`merge_runs`).
                _student_record = None
                _teacher_answered = False

                def _reply_record(record):
                    if _teacher_answered and _student_record is not None and record is not _student_record:
                        record = merge_runs(_student_record, record)
                    if timeline and timeline.run_id:
                        return {**record, "diagnostic_run_id": timeline.run_id}
                    return record
                # `B921`. The compaction this route did before the loop started
                # (the notice above), kept with the reply as the loop's own is,
                # so a reload says it whichever of the two shaped the context.
                if ctx.was_compacted:
                    _agent_notes.observe(
                        compacted_frame(ctx.context_length, _ctx_shaping(ctx, "compact")))
                _requested_model = sess.model
                _actual_model = None
                _agent_requested_route = _foreground_route_descriptors[0]
                _agent_actual_endpoint_id = _agent_requested_route.get("endpoint_id")
                _agent_actual_endpoint_label = _agent_requested_route.get("endpoint_label")
                _agent_round_models = {1: _requested_model}
                _agent_round_endpoint_ids = {1: _agent_actual_endpoint_id}
                _agent_round_endpoint_labels = {1: _agent_actual_endpoint_label}
                try:
                    # A Stop may arrive while the first checkpoint is still
                    # writing. Keep it inside the same partial-save handler.
                    if timeline:
                        await timeline.save("started")
                    from src.agent_tools import MAX_AGENT_ROUNDS as _DEFAULT_ROUNDS
                    from src.agent_loop import AGENT_METER_EVENT_TYPES   # `P4-08`/`P4-23`
                    from src.run_limits import configured_agent_caps   # `P7-10`
                    # Per-message tool budget and round cap from settings, read
                    # by `configured_agent_caps` — the one reading, which
                    # `GET /api/chat/agent-limits` also asks so the composer can
                    # say how far a run will go before it starts (`P7-10`,
                    # `Law 7`). It guards a hand-edited non-numeric value (the
                    # HTTP admin endpoint validates, but direct edits bypass it:
                    # 0 = unlimited, matching auth_routes set_settings()) and
                    # clamps the round cap to 1..200. The `try` stays so a
                    # failure here still cannot take the stream down.
                    try:
                        _agent_caps = configured_agent_caps()
                        _tool_budget = _agent_caps.tool_calls
                        _max_rounds = _agent_caps.rounds
                    except (TypeError, ValueError):
                        _tool_budget = 0
                        _max_rounds = _DEFAULT_ROUNDS

                    _forced_tools = None
                    if _search_enabled:
                        _forced_tools = set(WEB_TOOL_NAMES)
                        if _explicit_browser_intent:
                            _forced_tools |= set(_BROWSER_MCP_TOOLS)
                    elif _explicit_browser_intent:
                        _forced_tools = set(_BROWSER_MCP_TOOLS)

                    # `B1650`. The memories the turn named before the loop
                    # trimmed its request; a trim that left one out takes it
                    # off (`context_trimmed` below).
                    _memories_offered = list(ctx.used_memories or [])
                    # `B2241`. The reasoning cache consults this turn, unless it
                    # is one the cache may neither answer nor learn from: Nobody,
                    # a plan, an approval being replayed, a summoned agent, or a
                    # turn about an open document, email or attachment. Its scope
                    # is the Apollo space the chat works in, else the person's
                    # ordinary chats; a local-only space keeps it to local models.
                    # `B2242`: a chat turn is learned from by itself, once a
                    # request like it comes back (`learn_on_repeat`).
                    from src.reasoning_cache import gate as _reasoning_cache
                    _cache_consult = bool(_user) and not (
                        incognito or plan_mode or exact_tool_approval or _summoned
                        or active_doc or active_email_ctx or ctx.uploaded_files)
                    _cache_scope, _cache_local = "chat", False
                    if _cache_consult:
                        def _cache_where_off_the_loop():
                            _cdb = SessionLocal()
                            try:
                                return _reasoning_cache.chat_scope(_cdb, _user, session)
                            finally:
                                _cdb.close()
                        try:
                            _cache_scope, _cache_local = await asyncio.to_thread(
                                _cache_where_off_the_loop)
                        except Exception as _cache_err:   # help, never a gate
                            logger.info("Reasoning cache sits this turn out: %s", _cache_err)
                            _cache_consult = False
                    async for chunk in _reasoning_cache.around(stream_agent_loop(
                        sess.endpoint_url,
                        sess.model,
                        (_summoned.into(messages) if _summoned
                         else _apollo.into(messages, _apollo_frame) if _apollo_frame
                         else messages),
                        headers=sess.headers,
                        temperature=ctx.preset.temperature,
                        max_tokens=ctx.preset.max_tokens,
                        prompt_type=preset_id,
                        # `P2-13`. Both local clamps — pantheon-qwen3 here and
                        # MiniMax under it — leave a chosen temperature alone.
                        explicit_params=getattr(ctx.preset, "explicit_params", frozenset()),
                        # `B60`. Four of the six conditions that decide whether
                        # the skills index may ship are known only here — the
                        # user's preference, `incognito`,
                        # `allow_tool_preprocessing` and the casual-low-signal
                        # test — and none of them reached the loop, which built
                        # its own copy regardless. They arrive as one flag now.
                        # `B2127`. A summoned agent brings its own skills
                        # whole (`P24-26`), as a hired run does, and its kit
                        # has no `manage_skills`, so the person's catalogue
                        # would cost tokens and name a tool it cannot call.
                        # A project's own agent (`B2324`) brings none, and
                        # keeps the person's.
                        suppress_skills=(not ctx.skills_enabled) or (bool(_summoned) and not getattr(_summoned, "keeps_skills", False)),
                        max_tool_calls=_tool_budget,
                        max_rounds=_max_rounds,
                        # `P7-12`. These two are Settings' `agent_max_rounds`
                        # and `agent_max_tool_calls`, so a `manage_settings`
                        # raise of either may lengthen this run (never saved).
                        loop_caps_source="settings",
                        context_length=_selected_context_length,
                        active_document=active_doc,
                        active_email=active_email_ctx,
                        session_id=session,
                        history_session=sess,
                        disabled_tools=disabled_tools if disabled_tools else None,
                        tool_policy=tool_policy,
                        owner=_user,
                        fallbacks=_foreground_candidates[1:],
                        route_descriptors=_foreground_route_descriptors,
                        fallback_statuses=_foreground_policy.eligible_statuses,
                        fallback_on_empty=_foreground_policy.fallback_on_empty,
                        plan_mode=plan_mode,
                        approved_plan=approved_plan or None,
                        workspace=workspace or None,
                        relevant_tools=(
                            set(pending_tool_approval.selected_tools)
                            if exact_tool_approval
                            and pending_tool_approval
                            and pending_tool_approval.selected_tools
                            # `P24-26`. A summoned agent's tools are offered as
                            # they are, not guessed from the message (`B1414`).
                            else (set(_summoned.tools) if _summoned and _summoned.tools else None)
                        ),
                        forced_tools=_forced_tools,
                        # Apollo's chat keeps its own tools in reach on every
                        # turn (`src/apollo/frame.TOOLS`): a goal names none.
                        pinned_tools=((set(_apollo.TOOLS) if _apollo_frame and not _summoned else set())
                                      | ({"board"} if _held_cards else set())
                                      # `B3010`: the chat it was typed in, a call away.
                                      | ({"read_chat"} if _arrived is not None else set())) or None,
                        uploaded_files=ctx.uploaded_files,
                        defer_context_shaping=_foreground_policy.enabled,
                        external_untrusted_context_seen=external_untrusted_context_seen,
                        delegated_credential=_delegated_credential,
                        exact_approval=exact_tool_approval,
                    ), owner=_user, scope=_cache_scope, messages=messages,
                            workload="foreground", session_id=session,
                            disabled_tools=disabled_tools or None,
                            untrusted_seen=bool(external_untrusted_context_seen),
                            local_only=_cache_local, consult=_cache_consult,
                            learn_on_repeat=True):
                        if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                            try:
                                data = json.loads(chunk[6:])
                                if timeline:
                                    await timeline.observe(data)
                                _agent_notes.observe(data)   # `B915`
                                # `B1247`: the rows, for a reply the person stops.
                                _shown = _shown_tool_row(data, _approval_fingerprint(exact_tool_approval))
                                if _shown is not None:
                                    _shown_rows.append(_shown)
                                if "delta" in data:
                                    # Reasoning tokens arrive flagged thinking:true.
                                    # Forward them for the live indicator, but keep
                                    # them out of the saved reply (same as chat mode).
                                    if data.get("thinking"):
                                        thinking_response += data["delta"]
                                        # `P23-04` (CHAT-M-21): kept per round.
                                        _rt = max(int(_agent_rounds or 0), 1)
                                        while len(_round_thinking) < _rt:
                                            _round_thinking.append("")
                                        _round_thinking[_rt - 1] += data["delta"]
                                    else:
                                        full_response += data["delta"]
                                        _stream_set(session, partial=full_response)
                                        # `B1247`: per round, as the reasoning is.
                                        _rs = max(int(_agent_rounds or 0), 1)
                                        while len(_round_said) < _rs:
                                            _round_said.append("")
                                        _round_said[_rs - 1] += data["delta"]
                                    yield chunk
                                elif data.get("type") == "web_sources":
                                    web_sources = data.get("data", [])
                                    yield chunk
                                elif data.get("type") in (
                                    "tool_start", "tool_output", "agent_step",
                                    "doc_stream_open", "doc_stream_delta",
                                    "doc_update", "doc_suggestions", "ui_control",
                                    "rounds_exhausted", "budget_exceeded",
                                    "loop_breaker_triggered",
                                    "intent_nudge_exhausted",
                                    "ask_user",
                                    "plan_update",
                                ):
                                    if data.get("type") in agent_runs.STEER_HOLDS:
                                        current = agent_runs.draining_run(session)
                                        if current:
                                            current.paused = True
                                            current.steerable = False
                                    if data.get("type") == "agent_step":
                                        _event_round = data.get("round", 1)
                                        _agent_rounds = max(_agent_rounds, _event_round)
                                        _agent_round_models.setdefault(
                                            _event_round,
                                            _actual_model or _answered_by or _requested_model,
                                        )
                                        _agent_round_endpoint_ids.setdefault(
                                            _event_round,
                                            _agent_actual_endpoint_id,
                                        )
                                        _agent_round_endpoint_labels.setdefault(
                                            _event_round,
                                            _agent_actual_endpoint_label,
                                        )
                                    elif data.get("type") == "tool_start":
                                        _agent_tool_calls += 1
                                    yield chunk
                                elif data.get("type") == "fallback":
                                    # Selected model failed; a fallback answered.
                                    # Forward the notice and remember the real
                                    # model so metrics reflect it, not the masked
                                    # selected model.
                                    _answered_by = data.get("answered_by") or _answered_by
                                    _actual_model = _answered_by or _actual_model
                                    # `P4-05`. The chain of candidates and their
                                    # statuses. It was on the wire and read by
                                    # one line of a six-second toast; saving it
                                    # is what lets a reloaded reply still say
                                    # why it is answered by a model nobody
                                    # selected.
                                    _fallback_chain = {
                                        "selected_model": data.get("selected_model"),
                                        "answered_by": data.get("answered_by"),
                                        "failures": data.get("failures") or [],
                                    }
                                    if "answered_by_endpoint_id" in data:
                                        _agent_actual_endpoint_id = data.get("answered_by_endpoint_id")
                                    if data.get("answered_by_endpoint_label"):
                                        _agent_actual_endpoint_label = data.get("answered_by_endpoint_label")
                                    _event_round = data.get("round") or max(_agent_rounds, 1)
                                    _agent_round_models[_event_round] = _answered_by or _requested_model
                                    _agent_round_endpoint_ids[_event_round] = _agent_actual_endpoint_id
                                    _agent_round_endpoint_labels[_event_round] = _agent_actual_endpoint_label
                                    data["selected_model"] = data.get("selected_model") or _requested_model
                                    yield chunk
                                elif data.get("type") == "model_actual":
                                    _actual_model = data.get("model") or _actual_model
                                    if "endpoint_id" in data:
                                        _agent_actual_endpoint_id = data.get("endpoint_id")
                                    if data.get("endpoint_label"):
                                        _agent_actual_endpoint_label = data.get("endpoint_label")
                                    _event_round = data.get("round") or max(_agent_rounds, 1)
                                    _agent_round_models[_event_round] = _actual_model or _requested_model
                                    _agent_round_endpoint_ids[_event_round] = _agent_actual_endpoint_id
                                    _agent_round_endpoint_labels[_event_round] = _agent_actual_endpoint_label
                                    data["requested_model"] = _requested_model
                                    yield f'data: {json.dumps(data)}\n\n'
                                elif data.get("type") == "agent_terminal":
                                    terminal_metadata = dict(data.get("data") or {})
                                    last_metrics = terminal_metadata
                                    _teacher_answered = data.get("teacher") is True   # `B939`
                                    failure = terminal_metadata.get("failure") or {}
                                    failure_status = _normalize_http_status(
                                        failure.get("status")
                                    )
                                    failure_message = (
                                        f"Model request failed (HTTP {failure_status})"
                                        if failure_status is not None
                                        else "Model request failed"
                                    )
                                    current = agent_runs.draining_run(session)
                                    if current:
                                        current.failed = True
                                        current.steerable = False
                                    from src.agent_stops import GENERATION_STOPS
                                    guard = failure.get("code")
                                    if isinstance(guard, str) and guard in GENERATION_STOPS:
                                        # Only fixed server messages can enter the saved reply.
                                        failure_message = GENERATION_STOPS[guard]
                                        terminal_metadata["failure"] = {"code": guard, "status": None,
                                                                        "message": failure_message}
                                    else:
                                        terminal_metadata["failure"] = {
                                            "status": failure_status,
                                            "message": failure_message,
                                        }
                                    terminal_content = full_response.strip()
                                    if guard == "malformed_tool_output":
                                        # Keep the earlier rounds, not the broken tail.
                                        terminal_content = "\n\n".join(
                                            terminal_metadata.get("round_texts", [])[:-1]).strip()
                                    failure_note = f"[Agent stopped: {failure_message}]"
                                    if terminal_content:
                                        terminal_content = f"{terminal_content}\n\n{failure_note}"
                                    else:
                                        terminal_content = failure_note
                                    if not _terminal_saved:
                                        _terminal_record = _reply_record(terminal_metadata)   # `B939`
                                        _terminal_notes = _agent_notes.saved()   # `B915`
                                        _saved_id = save_assistant_response(
                                            sess,
                                            session_manager,
                                            session,
                                            terminal_content,
                                            _terminal_record,
                                            character_name=ctx.preset.character_name,
                                            web_sources=web_sources,
                                            rag_sources=ctx.rag_sources,
                                            used_memories=ctx.used_memories,
                                            fallback_chain=_fallback_chain,
                                            auto_escalation=_auto_escalation_payload if auto_escalated else None,
                                            incognito=incognito,
                                            agent_notes=_terminal_notes,
                                        )
                                        _terminal_saved = True
                                        _terminal_saved_id = _saved_id   # `B1031`
                                        # `B1032`: the saved record, so a student's
                                        # run before a teacher that failed is
                                        # counted too (`earlier_runs`).
                                        await asyncio.to_thread(accumulate_token_usage, session, _terminal_record, outcome="error")
                                        _stream_set(session, status="error")
                                        if _saved_id:
                                            yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                                    yield chunk
                                elif data.get("type") == "metrics":
                                    last_metrics = data.get("data", {})
                                    _reported_model = last_metrics.get("model")
                                    last_metrics["requested_model"] = last_metrics.get("requested_model") or _requested_model
                                    last_metrics["model"] = _reported_model or _actual_model or _answered_by or _requested_model
                                    _apply_shaping_metrics(last_metrics, ctx)
                                    # `B939`. Whose record this is. The frame
                                    # still goes out as the run sent it: the
                                    # browser keeps each run's cost under its
                                    # own key (`_metricsCostRecordId`).
                                    _teacher_answered = data.get("teacher") is True
                                    if not _teacher_answered:
                                        _student_record = last_metrics
                                    _metrics_event = {"type": "metrics", "data": last_metrics}
                                    # Inline teacher escalation marks its
                                    # recursively emitted events at the SSE
                                    # envelope. Preserve that non-secret marker
                                    # when normalizing metrics so the browser's
                                    # replay-stable ledger keeps primary and
                                    # teacher segments distinct.
                                    if data.get("teacher") is True:
                                        _metrics_event["teacher"] = True
                                    yield f'data: {json.dumps(_metrics_event)}\n\n'
                                elif data.get("type") == "context_trimmed":
                                    yield chunk
                                    # `B1650`. A memory the trim left out was
                                    # never sent, so the pill stops naming it
                                    # and the saved reply does not keep it: the
                                    # turn's `memories_used` again, without it.
                                    _sent = memories_sent(_memories_offered, (data.get("data") or {}).get(
                                        "memories_left_out"))
                                    if _sent != (ctx.used_memories or []):
                                        ctx.used_memories = _sent
                                        yield f"data: {json.dumps({'type': 'memories_used', 'data': _sent})}\n\n"
                                elif data.get("type") in AGENT_METER_EVENT_TYPES:
                                    # `P4-08` / `P4-23`. This chain forwards only
                                    # the types it names and drops the rest
                                    # without a word. `agent_prep` was never
                                    # named, so the one live prep signal the loop
                                    # sent died here; the meter's events are
                                    # read from the loop's own list instead.
                                    yield chunk
                                else:
                                    # `B904`. Everything the arms above do not
                                    # handle goes out as it came in. This chain
                                    # had no `else`, so a frame whose type it did
                                    # not name was dropped without a word: eleven
                                    # types the loop sends (`tool_progress`,
                                    # `tool_blocked`, `verifier`,
                                    # `skills_injected`, `steer_applied`,
                                    # `skill_saved`, `generated_image`,
                                    # `compacted`, `teacher_takeover`,
                                    # `escalation_failed`, `skill_save_failed`)
                                    # never reached a browser while the run was
                                    # live. A route that keeps its own list drops
                                    # the next new type the same way. The arms
                                    # above are for what this route must *do*
                                    # with a frame — accumulate it, save on it,
                                    # rewrite it — never for deciding what the
                                    # browser may see. Nothing the loop sends is
                                    # withheld (`B904`'s audit, type by type): it
                                    # is this user's own run.
                                    yield chunk
                            except json.JSONDecodeError:
                                yield chunk
                        elif chunk.startswith("event: "):
                            yield chunk
                        elif chunk == "data: [DONE]\n\n":
                            if _terminal_saved:
                                # `B1031`. The turn was saved at its terminal (a
                                # teacher whose model failed: its `agent_terminal`,
                                # then the student's loop's `[DONE]`). This arm
                                # saved it again — two failed replies after a
                                # reload, and the post-response tasks of a
                                # success — so now it saves nothing, and a note
                                # drawn since the save goes onto the saved reply.
                                _late_notes = _agent_notes.saved()
                                if _late_notes != _terminal_notes:
                                    _add_late_notes(sess, session, _terminal_saved_id, _late_notes)
                                yield chunk
                                continue
                            _reply = _reply_record(last_metrics or {})   # `B939`
                            _has_tool_events = bool(_reply.get("tool_events"))
                            if full_response or _has_tool_events:
                                _response_to_save = full_response or "Done."
                                # The reply's figures are the last run's, so the
                                # totals below count what they counted before.
                                _metrics_to_save = dict(_reply)
                                if not _metrics_to_save.get("thinking"):
                                    _metrics_to_save.update(_thinking_record(thinking_response, _round_thinking))
                                _saved_id = save_assistant_response(
                                    sess, session_manager, session, _response_to_save, _metrics_to_save,
                                    character_name=ctx.preset.character_name,
                                    web_sources=web_sources,
                                    rag_sources=ctx.rag_sources,
                                    used_memories=ctx.used_memories,
                                    fallback_chain=_fallback_chain,
                                    auto_escalation=_auto_escalation_payload if auto_escalated else None,
                                    incognito=incognito,
                                    agent_notes=_agent_notes.saved(),   # `B915`
                                )
                                # A Stop can arrive at message_saved or during
                                # post-processing. The reply is already in history.
                                _reply_saved = True
                                if _saved_id:
                                    yield f'data: {json.dumps({"type": "message_saved", "id": _saved_id})}\n\n'
                                await run_post_response_tasks(   # `B1618`: awaited, its counting off the loop
                                    sess, session_manager, session, message, _response_to_save,
                                    _metrics_to_save, ctx.uprefs, memory_manager, memory_vector, webhook_manager,
                                    incognito=incognito, compare_mode=compare_mode,
                                    character_name=ctx.preset.character_name,
                                                            agent_rounds=_agent_rounds,
                                    agent_tool_calls=_agent_tool_calls,
                                    skills_manager=skills_manager,
                                    owner=_user,
                                    extract_skills=(
                                        user_requested_agent
                                        and not tool_approval_continuation
                                    ),
                                    allow_background_extraction=(
                                        not tool_policy.block_all_tool_calls
                                        and not tool_approval_continuation
                                        and not _guest_turn   # `B2562`
                                        and not _runs_for.ended()
                                    ),
                                )
                            _stream_set(session, status="done")
                            yield chunk
                except (asyncio.CancelledError, GeneratorExit):
                    # Client disconnected — save partial response. Wrap
                    # the save in its own try so an exception inside
                    # add_message / save_sessions doesn't mask the
                    # original CancelledError (which prevented the
                    # outer finally from running and left _active_streams
                    # with a stale entry).
                    try:
                        # `B1247` (fx2-chat). A reply stopped while a step was
                        # still thinking is kept too — it showed its reasoning and
                        # its rows, and the reload draws them — not only one that
                        # had written words. With no tokens, the browser keeps
                        # its own cancelled line unless it explicitly handed
                        # that job to this run at Stop. A timeline by itself
                        # does not mean the browser ever saw the receipt.
                        _partial = full_response or any(str(t or "").strip() for t in _round_thinking)
                        _keep_empty = timeline and timeline.run_id and timeline.keep_empty_stop
                        if (_partial or _keep_empty) and not incognito and not (_terminal_saved or _reply_saved):
                            logger.info("Client disconnected mid-stream for session %s, saving partial response (%d chars)", session, len(full_response))
                            _stopped_content2, _stopped_md2 = clean_thinking_for_save(
                                full_response,
                                {
                                    "stopped": True,
                                    "model": _actual_model or _answered_by or _requested_model,
                                    "requested_model": _requested_model,
                                    "endpoint_id": _agent_actual_endpoint_id,
                                    "endpoint_label": _agent_actual_endpoint_label,
                                    "requested_endpoint_id": _agent_requested_route.get("endpoint_id"),
                                    "requested_endpoint_label": _agent_requested_route.get("endpoint_label"),
                                    "round_models": [
                                        _agent_round_models.get(i, _actual_model or _requested_model)
                                        for i in range(1, max(_agent_round_models, default=1) + 1)
                                    ],
                                    "round_endpoint_ids": [
                                        _agent_round_endpoint_ids.get(i)
                                        for i in range(1, max(_agent_round_models, default=1) + 1)
                                    ],
                                    "round_endpoint_labels": [
                                        _agent_round_endpoint_labels.get(i)
                                        for i in range(1, max(_agent_round_models, default=1) + 1)
                                    ],
                                },
                            )
                            # `P23-04` (CHAT-M-16): the reasoning and the name,
                            # as the chat-mode branch above keeps them.
                            if timeline and timeline.run_id:
                                _stopped_md2["diagnostic_run_id"] = timeline.run_id
                                if not _partial:
                                    _stopped_md2["cancelled"] = True
                            if not _stopped_md2.get("thinking"):
                                _stopped_md2.update(_thinking_record(thinking_response, _round_thinking))
                            # `B1247`: its rounds and its rows, so the reload
                            # draws the turn the person stopped as it was on screen:
                            # the rows, then one reply.
                            _stopped_rounds = max(len(_round_said), len(_round_thinking), 1)
                            if _shown_rows or _stopped_rounds > 1:
                                _stopped_md2["round_texts"] = [
                                    (_round_said[i] if i < len(_round_said) else "").strip()
                                    for i in range(_stopped_rounds)
                                ]
                            if _shown_rows:
                                _stopped_md2["tool_events"] = list(_shown_rows)
                            sess.add_message(ChatMessage("assistant", _stopped_content2, metadata=_stopped_md2))
                            session_manager.save_sessions()
                            if not compare_mode and needs_auto_name(getattr(sess, "name", "")):
                                _spawn_bg(auto_name_session(session_manager, sess), owner=getattr(sess, "owner", None))
                    except Exception:
                        logger.exception("Failed to save partial response on disconnect (session %s)", session)
                    raise
                finally:
                    _active_streams.pop(session, None)

        def _apollo_run_scope():
            """`B2429`. A turn in the person's own Apollo chat is one Apollo
            run: a labeled chat it reads widens the run and raises this chat
            (`src/apollo/label_scope.py`). Every other turn holds no scope."""
            if not _apollo_frame or not _user:
                return nullcontext()
            from src.apollo import label_scope as _label_scope
            return _label_scope.scope(_user, session,
                                      label_set=getattr(sess, "label_set", None) or None)

        async def _passed_on() -> AsyncGenerator[str, None]:
            """`B3010`. The agent's whole turn when the message was Apollo's:
            one line that says so, with the way to take it back."""
            line = _passback.passed_line(_door.note)
            if _door.message_id:
                yield f"data: {json.dumps({'type': 'user_message_saved', 'id': _door.message_id})}\n\n"
            yield f"data: {json.dumps({'delta': line})}\n\n"
            yield f"data: {json.dumps(_door.note)}\n\n"
            saved = await asyncio.to_thread(
                save_assistant_response, sess, session_manager, session, line, None,
                character_name=ctx.preset.character_name, agent_notes=[_door.note])
            if saved:
                yield f"data: {json.dumps({'type': 'message_saved', 'id': saved})}\n\n"
            yield "data: [DONE]\n\n"

        async def _safe_stream() -> AsyncGenerator[str, None]:
            """Wrapper that guarantees _active_streams cleanup even if stream_with_save
            raises before reaching a mode-specific finally block."""
            try:
                # `B1736`. The model's reaction marker never reaches the
                # screen: the filter sends it as a `reaction` event instead.
                _reaction_filter = _message_reactions.ReactionStreamFilter() if _reactions_on else None
                with _reasoning_effort.turn_scope(_turn_reasoning_level), \
                        _message_reactions.turn_scope(_reactions_on), \
                        _nobody.turn_scope(turn_policy), \
                        _route_locality.guard_scope(_route_guard), \
                        _passback.making(_arrived), \
                        _apollo_run_scope():   # `B2097` / `B2400` / `B2429` / `B3010`
                    if _door is not None:
                        # The page hears at once that the turn began: a look
                        # on a slow local model takes a moment.
                        yield ": looking\n\n"
                        await _door.decide(_passback.ask_with(sess.endpoint_url, sess.model, sess.headers), request)
                        if _door.gone:
                            async for chunk in _passed_on():
                                yield chunk
                            return
                        _run_now = agent_runs.get_active_run(session)
                        if _run_now is not None and _run_now.task is asyncio.current_task():
                            _run_now.steerable = bool(_turn_is_steerable)
                    nonlocal timeline
                    worker = agent_runs.draining_run(session)
                    if (worker and (_apollo_frame or chat_mode == "agent") and _turn_is_steerable and owner
                            and not _guest_turn and not incognito and turn_policy == _nobody.OPEN
                            and request_is_a_person(request)):
                        from src.agent_timeline import Timeline
                        worker.timeline = timeline = Timeline(session, owner)
                    async for chunk in stream_with_save():
                        if _reaction_filter is None:
                            yield chunk
                            continue
                        for _out in _reaction_filter.feed(chunk):
                            yield _out
                    if _reaction_filter is not None:
                        for _out in _reaction_filter.flush():
                            yield _out
            finally:
                draining = agent_runs.draining_run(session)
                if draining:
                    draining.steerable = False
                    clear_steers(session)
                _active_streams.pop(session, None)
                # `B1653`. The memories this turn sent have their use count
                # raised here, once, however the turn ended: `ctx.used_memories`
                # is settled by now — the agent loop's `context_trimmed`
                # notices and the answering fallback's trim have taken off what
                # no request carried (`B1650`).
                await count_turn_memories(chat_processor, getattr(ctx, "used_memories", None))

        # Compare panes are short-lived, single-shot generations whose sessions
        # exist only to drive that one pane — there's nothing to "resume" and
        # the user expects the pane's Stop button (which aborts the fetch,
        # closing this SSE) to promptly cancel the upstream LLM call. Detaching
        # them would keep burning upstream tokens/compute after the pane is
        # stopped or the comparison is abandoned, and would surface a stale
        # "still streaming" /resume target for a session nobody will revisit.
        #
        # So: stream them directly (no agent_runs wrapping). Starlette cancels
        # the underlying async generator (raising CancelledError/GeneratorExit
        # inside it) as soon as it notices the client disconnected — which the
        # mode-specific except blocks above already handle by saving the
        # partial response exactly once. This stops the upstream call promptly
        # without waiting on the next streamed chunk.
        #
        # Normal chat/agent streams keep the DETACHED behavior below: they
        # survive the client closing the tab / navigating away. The SSE response just subscribes (replay
        # buffered output + live); dropping the SSE only removes a subscriber —
        # the run keeps going and saves the assistant message on completion
        # regardless. Reconnect via /api/chat/resume.
        if compare_mode:
            return StreamingResponse(_safe_stream(), media_type="text/event-stream")

        # Registering the run also decides whether it can be steered, and the
        # answer is the one the stream already announced — computed once beside
        # `_effective_mode` rather than a second time here, so the refusal and
        # the affordance cannot disagree (`B14`, `Law 13`). `compare_mode` has
        # returned above, so the clause folded into `_turn_is_steerable` for the
        # announcement's sake changes nothing on this path.
        if _arrived is not None:
            # `B3010`. A turn the person started here meanwhile is not cut off
            # by one that was passed on.
            while agent_runs.is_active(session):
                await asyncio.sleep(0.5)
        _detached_run = agent_runs.start(
            session,
            _safe_stream(),
            # `B3010`. Not while it is asked whom the message is for: a word
            # taken then would be read by nobody.
            steerable=_turn_is_steerable and _door is None,
        )
        return StreamingResponse(
            agent_runs.subscribe(session, _detached_run),
            media_type="text/event-stream",
            headers={"X-Pantheon-Run-Id": _detached_run.run_id},
        )

    # `B3010`. The chat's own door, for a message passed on to Apollo and for
    # one the person took back: this route itself, so every check it makes on
    # a message typed there is made on these too.
    async def _turn_door(request: Request, *, session: str, words: str, form: Dict[str, Any], **marks) -> Optional[str]:
        answer = await chat_stream(_passback.request_like(
            request, {**form, "message": words, "session": session}, **marks))
        return answer.headers.get("X-Pantheon-Run-Id")

    async def _steer_door(request: Request, *, session: str, words: str) -> bool:
        await asyncio.to_thread(_verify_session_owner, request, session)
        return bool(submit_steer(session, words).get("accepted"))

    _passback.DOORS.update(turn=_turn_door, steer=_steer_door)

    # ------------------------------------------------------------------ #
    # GET /api/chat/resume — reconnect to a detached run that's still going
    # (e.g. after reopening a session whose agent kept running in the background)
    # ------------------------------------------------------------------ #
    @router.get("/api/chat/resume/{session_id}")
    async def chat_resume(request: Request, session_id: str) -> StreamingResponse:
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        _active_run = agent_runs.get_active_run(session_id)
        if _active_run is None:
            raise HTTPException(404, "No active run for this session")
        # Stop becomes available as soon as the resume headers arrive,
        # before the reader can replay the first event with its receipt.
        headers = {"X-Pantheon-Run-Id": _active_run.run_id}
        if _active_run.timeline and _active_run.timeline.run_id:
            headers["X-Pantheon-Keep-Stop"] = "1"
        return StreamingResponse(
            agent_runs.subscribe(session_id, _active_run),
            media_type="text/event-stream",
            headers=headers,
        )

    # ------------------------------------------------------------------ #
    # POST /api/chat/stop — cancel a detached run (Stop button). Closing the SSE
    # no longer stops it (it's detached), so the Stop button must call this.
    # ------------------------------------------------------------------ #
    @router.post("/api/chat/stop/{session_id}")
    async def chat_stop(request: Request, session_id: str) -> Dict[str, Any]:
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        _expected_run_id = request.headers.get("X-Pantheon-Run-Id")
        _run = agent_runs.get_active_run(session_id)
        stopped = agent_runs.stop(session_id, _expected_run_id)
        out: Dict[str, Any] = {"stopped": stopped}
        if stopped:
            # A view with a bound receipt asks this exact run to keep its
            # cancelled line. Set this before yielding to the cancelled task.
            # The receipt id always comes from the worker, never the client.
            if (_run and _run.timeline and request.headers.get("X-Pantheon-Keep-Stop") == "1"):
                _run.timeline.keep_empty_stop = True
            # `B1205`: what the run saved on its way out, so the bubble the
            # person stopped can say the same words the reload will.
            saved = await _what_the_stop_saved(session_manager, session_id, _run)
            if saved:
                out["saved"] = saved
        return out

    # ------------------------------------------------------------------ #
    # POST /api/chat/steer — redirect the run that is already in flight
    # (P6-18). The queue holds the NEXT message; this carries a correction for
    # the one running, which `src/agent_loop.py` delivers at the next round
    # boundary. Verdicts ride in the body, not in an HTTPException: the client
    # renders `reason` and FastAPI's error shape carries only `detail`.
    #
    # Every status this route can answer with:
    #   200  probe answered, or the steer reached the inbox
    #   400  malformed body, empty steer, or one over STEER_MAX_CHARS
    #   401  no authenticated caller (auth on, nobody signed in)
    #   403  not the caller's session, or no such session — one refusal, so
    #        neither can be told from the other
    #   409  no run that can consume a steer is in flight
    #   429  STEER_MAX_PENDING already waiting
    # 404/405/501 are absent by construction; see `_STEER_REFUSAL_STATUS`.
    # ------------------------------------------------------------------ #
    async def _look_door(request: Request, *, owner: str, session: str):
        """The model that is asked whom words are for: the chat's own, held to
        what the chat's turns are held to. None when it may not be asked."""
        sess = session_manager.get_session(session)
        policy = await asyncio.to_thread(_nobody.session_policy, sess)
        if not policy.keeps_history or not getattr(sess, "endpoint_url", "") or not getattr(sess, "model", ""):
            return None
        _, guard = await asyncio.to_thread(_turn_route_guard, owner, session)
        try:
            await asyncio.to_thread(_refuse_for_route, guard, sess.endpoint_url)
        except HTTPException:
            return None
        await asyncio.to_thread(resolve_session_auth, sess, session, owner=owner)
        ask = _passback.ask_with(sess.endpoint_url, sess.model, sess.headers)

        async def _guarded(messages):
            with _route_locality.guard_scope(guard):
                return await ask(messages)
        return _guarded

    _passback.DOORS["look"] = _look_door

    @router.post("/api/chat/steer/{session_id}")
    async def chat_steer(request: Request, session_id: str) -> JSONResponse:
        # Decided before the body is read, so the probe below cannot become a
        # cheaper route to session state than the steer itself — it reports
        # whether a run is live, which is the owner's business alone.
        #
        # `_verify_session_owner` refuses "not yours" and "no such session"
        # identically, which is what keeps this off being an existence oracle;
        # its status is re-stamped 403 here, with its wording untouched, and
        # only for the codes it uses for that refusal. 404 cannot leave this
        # route: `chatStream.js` reads 404/405/501 as "this build has no steer
        # transport" and retires the control for the rest of the page's life,
        # so a steer aimed at a session another tab has just deleted used to
        # kill steering in this one and report it as unsupported by the server.
        # A caller with no session at all still gets 401 from the same call —
        # that is authentication, not ownership, and stays as it is.
        try:
            await asyncio.to_thread(_verify_session_owner, request, session_id)
        except HTTPException as exc:
            if exc.status_code == 404:
                raise HTTPException(403, exc.detail)
            raise

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "Invalid JSON")

        # The capability probe fires when the first run of the page starts —
        # `chatStream.js` calls it from its `pantheon:chat-busy-change`
        # listener, on the active edge — and only asks whether this build has
        # the route, so it answers without touching the inbox. (It used to say
        # "once on page load, before the user has typed anything"; there has
        # never been a call site that early, and a reader who believed it would
        # look for a probe that never fires on an idle page.)
        #
        # `is True`, not truthiness: `{"probe": "no"}` is a string and would
        # have read as a probe, while `{"probe": 0}` fell through to the steer
        # path. The wire type for a flag is a bool.
        #
        # The reply used to also carry `"active"`. Nothing read it —
        # `probeSteerSupport` branches on `res.status` alone — so it was a
        # liveness answer with no reader (`Law 13`), and it reported
        # `is_active`, which is not the question a steer is gated on anyway.
        ticket = body.get("steer_id", "")
        expected = body.get("run_id", "")
        if "steer_id" in body or "run_id" in body:
            if not all(isinstance(k, str) and re.fullmatch(r"[0-9a-f]{32}", k) for k in (ticket, expected)):
                raise HTTPException(400, "Invalid steer identity")
        if body.get("probe") is True:
            if ticket:
                return JSONResponse({"supported": True, "state": agent_runs.steer_receipt(
                    session_id, expected, ticket)})
            return JSONResponse({"supported": True})

        # Liveness is agent_runs' question and is deliberately not re-decided
        # inside agent_loop (`Law 14`), so the gate belongs here — but the
        # predicate is `is_steerable`, not `is_active`. This comment used to
        # justify the gate with `is_active` behind it, and described an outcome
        # the gate did not prevent: `is_active` is true for a plain chat or
        # image-generation stream as well, neither of which ever calls
        # `consume_steers_for_round`, so a steer sent during one was accepted,
        # reported to the user as landing at the next step, and then dropped by
        # `clear_steers` — exactly the loss the sentence claimed was avoided.
        # With `is_steerable` the refusal happens instead, and the client falls
        # back to the queue on `no_active_run`, which is what makes the words
        # survive.
        if not agent_runs.is_steerable(session_id):
            return JSONResponse(
                # `pending` on every verdict, refusals included: `submit_steer`
                # reports the backlog even when it refuses, and a client that
                # has to special-case one reason for a missing field is a
                # client that will forget to.
                {"accepted": False, "reason": "no_active_run",
                 "pending": len(pending_steers(session_id))},
                status_code=_STEER_REFUSAL_STATUS["no_active_run"],
            )

        target = agent_runs.get_active_run(session_id)
        text = body.get("text")
        if ticket:
            import hashlib

            if not target or target.run_id != expected or not target.steerable:
                return JSONResponse({"accepted": False, "reason": "run_changed", "pending": 0},
                                    status_code=409)
            # Reserve before the optional passback decision can yield. A retry
            # must never hand an action to a second worker, even on a lost ACK.
            words = text.strip() if isinstance(text, str) else ""
            if not words or len(words) > STEER_MAX_CHARS:
                return JSONResponse({"accepted": False, "reason": "empty" if not words else "too_long",
                                     "pending": len(pending_steers(session_id))}, status_code=400)
            fingerprint = hashlib.sha256(words.encode("utf-8", "surrogatepass")).digest()
            if ticket in target.steer_receipts:
                if target.steer_fingerprints.get(ticket) != fingerprint:
                    return JSONResponse({"accepted": False, "reason": "ticket_conflict",
                                         "pending": len(pending_steers(session_id))}, status_code=409)
                state = agent_runs.steer_receipt(session_id, target.run_id, ticket)
                return JSONResponse({"accepted": state in {"pending", "applied", "handed"}, "state": state,
                                     "steer_id": ticket, "pending": len(pending_steers(session_id))})
            target.steer_receipts[ticket] = "checking"
            target.steer_fingerprints[ticket] = fingerprint
        # `B3010`. A word to a working agent may be for Apollo too. Passed on,
        # it never reaches the run; the page draws `handed` in place of the
        # steer. Unsure, the run gets it and the page offers to pass it on.
        crossed = None
        if isinstance(text, str) and len(text) <= STEER_MAX_CHARS and _passback.may_be_for_apollo(text):
            _run = _active_streams.get(session_id) or {}
            _to = _coding_agent(_run.get("surface"), _run.get("agent"))
            try:
                crossed = await _passback.typed(
                    request, effective_user(request), text, session=session_id, agent_id=_run.get("agent_id") or "",
                    name=_to[0], job=_to[1],
                    how={**{k: v for k, v in (_run.get("how") or {}).items() if k != "attachments"}, "door": "steer"},
                    split=False)
            except (asyncio.CancelledError, Exception):
                if ticket:
                    target.steer_receipts[ticket] = "held"
                raise
        if crossed is not None and crossed.gone:
            if ticket:
                target.steer_receipts[ticket] = "handed"
            return JSONResponse({"accepted": True, "handed": _passback.handed(crossed),
                                 "pending": len(pending_steers(session_id))})
        if (not agent_runs.is_steerable(session_id)
                or target is not agent_runs.get_active_run(session_id)
                or (ticket and not target.steerable)):
            if ticket:
                target.steer_receipts[ticket] = "held"
            return JSONResponse({"accepted": False, "reason": "no_active_run",
                                 "pending": len(pending_steers(session_id))},
                                status_code=_STEER_REFUSAL_STATUS["no_active_run"])
        verdict = submit_steer(session_id, text if isinstance(text, str) else "", ticket=ticket)
        if ticket:
            if verdict.get("accepted"):
                target.steer_receipts[ticket] = "pending"
                verdict["steer_id"] = ticket
            else:
                target.steer_receipts.pop(ticket, None)
                target.steer_fingerprints.pop(ticket, None)
        if verdict.get("accepted"):
            if crossed is not None and crossed.note:
                verdict = {**verdict, "handed": _passback.handed(crossed)}
            return JSONResponse(verdict)
        return JSONResponse(
            verdict,
            status_code=_STEER_REFUSAL_STATUS.get(verdict.get("reason"), 400),
        )

    # ------------------------------------------------------------------ #
    # GET /api/chat/stream_status — check if a stream is active for a session
    # ------------------------------------------------------------------ #
    @router.get("/api/chat/stream_status/{session_id}")
    async def chat_stream_status(request: Request, session_id: str) -> Dict[str, Any]:
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        # A detached run can still be going even if _active_streams was popped;
        # report it as active so the client knows to reconnect via /resume.
        # Read once via .get() to avoid a KeyError race between the membership
        # check and the indexed read if a sibling stream's finally pops the
        # entry in between (same pattern _stream_set already uses).
        rec = _active_streams.get(session_id)
        if rec is None:
            if agent_runs.is_active(session_id):
                return {"status": "streaming", "detached": True, "active": True}
            # `P23-04` (PERF-M-7). The probe every chat switch makes: "nothing
            # is streaming" is the ordinary answer, not a missing resource. It
            # was a 404, so every chat open printed a console error; measured
            # on `9560d50`, two per switch (this one and research's status).
            return {"status": "idle", "active": False}
        return {**rec, "active": True}

    # (`B1482`: `POST /api/inject_context/{session_id}` was here, with no caller.)

    # ------------------------------------------------------------------ #
    # GET /api/search — search across chat messages
    # ------------------------------------------------------------------ #
    @router.get("/api/search")
    async def search_messages(
        request: Request,
        q: str = Query("", min_length=0),
        limit: int = Query(20, ge=1, le=100),
        chats: bool = Query(False),
    ) -> Any:
        """The messages that hold ``q`` — a list, as `/find` reads it.

        `B1249`. With ``chats=1`` (the Ctrl+K palette) the answer is
        ``{"chats": [...], "results": [...]}``: the chats whose *name* holds the
        words as well, which the message search never looked at, so a chat could
        not be found by its own title.

        `P9-15c`. Each result says how it was found (`match`: keyword, meaning
        or both), and the palette's answer carries ``meaning`` —
        ``{"meaning": bool, "sentence": str}`` — the line that says whether the
        search looked by meaning, and why not when it did not."""
        if not q or not q.strip():
            return {"chats": [], "results": []} if chats else []

        _user = effective_user(request)
        # `P9-15c`. Keyword and meaning in one list; `meaning` says which was
        # searched, and why not when it was not. Off the event loop, because
        # the meaning half embeds the query.
        meaning: dict = {}
        found = await asyncio.to_thread(
            search_session_messages,
            q,
            limit=limit,
            owner=_user,
            restrict_owner=_user is not None,
            include_legacy_owner=False,
            report=meaning,
        )
        results = [result.to_dict() for result in found]
        if not chats:
            return results
        from routes.session_routes import _HIDDEN_SYSTEM_SESSION_NAMES
        return {
            "chats": await asyncio.to_thread(
                search_session_titles,
                q,
                owner=_user,
                restrict_owner=_user is not None,
                include_legacy_owner=False,
                hidden_names=(*_nobody.NOBODY_SESSION_NAMES, *_HIDDEN_SYSTEM_SESSION_NAMES),
            ),
            "results": results,
            "meaning": meaning,
        }

    # ------------------------------------------------------------------ #
    # POST /api/rewrite — lightweight rewrite of last AI message (no tools)
    # ------------------------------------------------------------------ #
    @router.post("/api/rewrite")
    async def rewrite_message(request: Request) -> StreamingResponse:
        """Rewrite the last AI message with an instruction (shorter/simpler/etc).

        Unlike the full chat pipeline, this does NOT run the agent loop or tools.
        It just asks the LLM to rewrite the given text.
        """
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON")

        session_id = body.get("session_id")
        original_text = body.get("original_text", "")
        instruction = body.get("instruction", "")

        if not session_id or not original_text or not instruction:
            raise HTTPException(400, "session_id, original_text, and instruction are required")

        await asyncio.to_thread(_verify_session_owner, request, session_id)

        try:
            sess = session_manager.get_session(session_id)
        except (KeyError, SessionNotFoundError):
            raise HTTPException(404, CHAT_GONE)

        messages = [
            {"role": "system", "content": (
                "You are rewriting a previous response. Follow the instruction exactly. "
                "Output ONLY the rewritten text — no preamble, no explanation, no meta-commentary. "
                "Preserve any formatting (markdown, code blocks, lists) from the original."
            )},
            {"role": "user", "content": (
                f"Here is the original response:\n\n{original_text}\n\n"
                f"Instruction: {instruction}"
            )},
        ]

        async def stream_rewrite() -> AsyncGenerator[str, None]:
            full_response = ""
            try:
                async for chunk in stream_llm(
                    sess.endpoint_url,
                    sess.model,
                    messages,
                    headers=sess.headers,
                    temperature=0.7,
                    # 0 = let the server decide (no cap). A hardcoded 4096 made
                    # local reasoning models (Qwen3 / R1) burn the whole budget
                    # inside <think> and emit no rewrite — the bubble just hung
                    # on "Rewriting...". Same fix as the chat max_tokens cap.
                    max_tokens=0,
                    tools=None,
                ):
                    if chunk.startswith("data: ") and not chunk.startswith("data: [DONE]"):
                        try:
                            data = json.loads(chunk[6:])
                            if "delta" in data:
                                # Forward the chunk (so the client can show a
                                # thinking indicator) but DON'T fold reasoning
                                # tokens into the saved rewrite — only real
                                # content. reasoning_content arrives flagged
                                # with thinking:true.
                                if not data.get("thinking"):
                                    full_response += data["delta"]
                                yield chunk
                        except json.JSONDecodeError:
                            yield chunk
                    elif chunk.startswith("event: "):
                        yield chunk
                    elif chunk == "data: [DONE]\n\n":
                        # Update the last assistant message in session history.
                        # Strip reasoning-model <think> blocks so the persisted
                        # rewrite is just the rewritten text, not its scratchpad.
                        from src.research_utils import strip_thinking
                        full_response = strip_thinking(full_response).strip() or full_response
                        if full_response:
                            for msg in reversed(sess.history):
                                if (isinstance(msg, ChatMessage) and msg.role == 'assistant') or \
                                   (isinstance(msg, dict) and msg.get('role') == 'assistant'):
                                    if isinstance(msg, ChatMessage):
                                        msg.content = full_response
                                    else:
                                        msg['content'] = full_response
                                    break
                            # Update in DB too
                            from core.label_stores import session_db   # `B2427`
                            db = session_db(session_id, SessionLocal)
                            try:
                                db_msg = (
                                    db.query(DBChatMessage)
                                    .filter(DBChatMessage.session_id == session_id, DBChatMessage.role == 'assistant')
                                    .order_by(DBChatMessage.timestamp.desc())
                                    .first()
                                )
                                if db_msg:
                                    db_msg.content = full_response
                                    db.commit()
                            except Exception as e:
                                logger.warning("Failed to update rewritten message in DB: %s", e)
                                db.rollback()
                            finally:
                                db.close()
                            session_manager.save_sessions()
                        yield chunk
            except Exception as e:
                logger.error("Rewrite stream error: %s", e)
                yield f'event: error\ndata: {json.dumps({"error": str(e), "status": 500})}\n\n'

        return StreamingResponse(stream_rewrite(), media_type="text/event-stream")

    @router.post("/api/chat/next-step")
    async def next_step_suggestion(request: Request) -> Dict[str, Any]:
        """`B1739`. One sentence the person would most likely send next, for
        the composer to offer as ghost text once a reply has finished (Tab
        takes it; nothing is sent for them). Asked of the chat's own model,
        which is the one already loaded. Not as `background` work: that waits
        for the UI to go quiet, and this request is the UI. Instead the call
        is dropped the moment the page lets go of it (the person typed or
        sent), so a local model's one slot is back for their send at once.
        Every failure is an empty answer: a missing suggestion is nothing the
        person needs to hear about."""
        from src import next_step as _next_step
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Invalid JSON")
        session_id = str((body or {}).get("session_id") or "").strip()
        if not session_id:
            raise HTTPException(400, "session_id is required")
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            sess = session_manager.get_session(session_id)
        except (KeyError, SessionNotFoundError):
            raise HTTPException(404, CHAT_GONE)
        messages = _next_step.build_messages(getattr(sess, "history", None) or [])
        if not messages or not sess.endpoint_url or not sess.model:
            return {"suggestion": ""}
        # The owner's LM Studio log, 2026-11-07: Gemma ignored the thinking
        # switch and reasoned 221-616 tokens (15-60 s of the one GPU) for a
        # five-word suggestion. A ceiling bounds that; a suggestion that does
        # not fit is simply not offered.
        call = asyncio.ensure_future(llm_call_async(
            sess.endpoint_url, sess.model, messages, headers=sess.headers,
            temperature=0.4, max_tokens=NEXT_STEP_MAX_TOKENS, timeout=60, max_retries=1,
            thinking=False,   # `B1755`: one short sentence needs no reasoning pass
        ))
        try:
            while not call.done():
                if await request.is_disconnected():
                    call.cancel()
                    return {"suggestion": ""}
                await asyncio.wait({call}, timeout=0.25)
            answer = call.result()
        except asyncio.CancelledError:
            call.cancel()
            return {"suggestion": ""}
        except Exception as exc:
            logger.info("next-step suggestion skipped: %s", type(exc).__name__)
            return {"suggestion": ""}
        return {"suggestion": _next_step.clean(answer)}

    @router.get("/api/chat/reasoning-effort")
    async def reasoning_effort_levels(
        request: Request,
        model: str = "",
        endpoint_id: str = "",
        endpoint_url: str = "",
    ) -> Dict[str, Any]:
        """Whether the selected model takes a reasoning effort, and how each
        level reaches it — so the composer shows its selector only where it
        does something. Resolves the selection as a send would; string
        matching only, no request leaves (`Law 16`)."""
        owner = effective_user(request)
        selected_id = str(endpoint_id or "").strip()
        selected_url = str(endpoint_url or "").strip()

        def _support():
            run_url = selected_url
            if selected_id or selected_url:
                try:
                    resolved = _selected_registered_endpoint(selected_id, selected_url, owner=owner)
                except Exception:
                    logger.warning("reasoning effort: selected endpoint lookup failed", exc_info=True)
                    resolved = None
                if resolved:
                    run_url = resolved[0]
            return _reasoning_effort.effort_support(run_url, str(model or "").strip())

        return await asyncio.to_thread(_support)

    @router.get("/api/chat/model-room")
    async def model_room(
        request: Request,
        model: str = "",
        endpoint_id: str = "",
        endpoint_url: str = "",
    ) -> Dict[str, Any]:
        """`B2510`. Whether the selected model has to unload another from its
        local model server first (`src/model_swap.plan`), for the Code IDE's
        picker to say so. Only a registered endpoint the person may use is
        asked (owner-filtered, as a send resolves it); a URL nobody registered
        is not fetched. The answer names models and the server's kind (LM
        Studio, Ollama), never its address."""
        owner = effective_user(request)
        selected_id = str(endpoint_id or "").strip()
        selected_url = str(endpoint_url or "").strip()
        picked = str(model or "").strip()

        def _plan():
            from src import model_swap
            none = {"action": model_swap.ACTION_NONE, "say": ""}
            if not picked or not (selected_id or selected_url):
                return none
            try:
                resolved = _selected_registered_endpoint(selected_id, selected_url, owner=owner)
            except Exception:
                logger.warning("model room: selected endpoint lookup failed", exc_info=True)
                resolved = None
            if not resolved:
                return none
            p = model_swap.plan(resolved[0], picked)
            return {k: p.get(k) for k in ("action", "why", "by", "server", "unload",
                                          "need_gb", "room_gb", "basis", "say")}

        return await asyncio.to_thread(_plan)


    # ------------------------------------------------------------------ #
    # P7-10 — how far an agent run may go, asked before it starts.
    #
    # "How far can it run unattended" sat in the Tools tab, and the tab is not
    # even the answer: on local inference `H08` lifts a step cap nobody pinned
    # to 100,000. The loop has sent the limits it actually enforces since
    # `P4-23`, but only once a run is under way. This is the same answer before
    # one exists, for the model the composer has selected: the caps are read
    # the way `chat_stream` reads them (`configured_agent_caps`), the selected
    # endpoint is resolved the way a send resolves it
    # (`_selected_registered_endpoint`, owner-filtered), and the lift is the
    # loop's own (`agent_run_limits`). Nothing is re-derived here or in the
    # browser (`Law 7`).
    #
    # What an unregistered URL does: the send falls back to the session's own
    # stored URL, which is the string the composer sends as `endpoint_url` — so
    # that string is classified as it stands. Classifying is string parsing and
    # nothing else; no request leaves for it (`Law 16`), and the answer names no
    # endpoint, key or host (`Law 17`: the reader is the caller, about the
    # caller's own next run).
    # ------------------------------------------------------------------ #

    @router.get("/api/chat/agent-limits")
    async def agent_limits(
        request: Request,
        endpoint_id: str = "",
        endpoint_url: str = "",
    ) -> Dict[str, Any]:
        """The step and tool-call limits an agent run on the selected model
        would be held to — the four limit keys of the run's first
        `agent_budget` frame, before there is a run."""
        from src.agent_loop import agent_run_limits
        from src.run_limits import (
            AGENT_MAX_ROUNDS_KEY,
            AGENT_MAX_ROUNDS_RANGE,
            AGENT_MAX_TOOL_CALLS_KEY,
            cap_is_owner_set,
            configured_agent_caps,
        )

        owner = effective_user(request)
        selected_id = str(endpoint_id or "").strip()
        selected_url = str(endpoint_url or "").strip()

        def _limits():
            run_url = ""
            if selected_id or selected_url:
                try:
                    resolved = _selected_registered_endpoint(selected_id, selected_url, owner=owner)
                except Exception:
                    logger.warning("agent limits: selected endpoint lookup failed", exc_info=True)
                    resolved = None
                run_url = resolved[0] if resolved else selected_url
            caps = configured_agent_caps()
            return agent_run_limits(run_url, caps.rounds, caps.tool_calls)

        # `B1580`: the endpoint lookup and the local-endpoint question read the
        # endpoints table — in a worker thread, not on the event loop.
        limits = await asyncio.to_thread(_limits)
        # `P7-12`. Part of "how far can it run unattended": the assistant may
        # raise a limit nobody typed for one run on its own, up to what a
        # person could type, and has to ask before raising one somebody did.
        # The same pin the gate reads (`cap_is_owner_set`), so the promise and
        # the card cannot disagree about which limits are whose.
        limits.update({
            "round_limit_raise": (
                "asks_you" if cap_is_owner_set(AGENT_MAX_ROUNDS_KEY) else "without_asking"),
            "round_limit_raise_ceiling": AGENT_MAX_ROUNDS_RANGE[1],
            "tool_call_limit_raise": (
                "asks_you" if cap_is_owner_set(AGENT_MAX_TOOL_CALLS_KEY) else "without_asking"),
        })
        return limits

    # ------------------------------------------------------------------ #
    # Standing allow rules for the `allow_listed` trust rung (P7-04)
    #
    # These live in this module because it is already where a tool approval is
    # answered — `tool_approval_id` / `tool_approval_decision` above resolve the
    # "allow this once" card. A rule is the durable form of the same answer, so
    # both now share one module and one vocabulary rather than sitting in two
    # surfaces that can drift.
    #
    # `require_user` before anything else: it 403s bearer API tokens (no token
    # scope grants the right to lower an owner's confirmation gate) and 401s an
    # unauthenticated caller. The owner is then resolved from the request and
    # never from the body — see `_allow_rule_owner`.
    # ------------------------------------------------------------------ #

    @router.get("/api/tool-allow-rules")
    async def list_tool_allow_rules(request: Request) -> Dict[str, Any]:
        """Every standing allow rule belonging to the caller.

        Listable is half of revocable: a grant nobody can see is one nobody
        thinks to take back.
        """
        owner = _allow_rule_owner(request)
        return {
            "rules": await asyncio.to_thread(tool_allow_rules.list_rules, owner),  # `B1580`
            # The vocabulary travels with the list so a chooser is built from
            # the store's own kinds. Hardcoding the three strings client-side
            # would be a second vocabulary, and a kind added to one and not the
            # other renders as a blank option or an unsubmittable form.
            "match_kinds": list(tool_allow_rules.MATCH_KINDS),
            "effects": list(tool_allow_rules.EFFECTS),   # `B2328`, the same reason
        }

    @router.post("/api/tool-allow-rules")
    async def create_tool_allow_rule(
        request: Request,
        body: ToolAllowRuleCreate,
    ) -> Dict[str, Any]:
        owner = _allow_rule_owner(request)
        if body.owner is not None and body.owner.strip() != owner:
            # Refused rather than quietly rewritten to the caller. A client that
            # believes it is writing a rule for someone else has to be told it
            # is not, or the mistake ships as a rule in the wrong list.
            raise HTTPException(403, "An allow rule can only be created for yourself")
        try:
            return await asyncio.to_thread(  # `B1580`: a row, written off the loop
                tool_allow_rules.create_rule,
                owner,
                body.tool_name,
                body.match_kind,
                body.pattern,
                effect=body.effect or "allow",
                project=body.project or "",
            )
        except tool_allow_rules.AllowRuleError as exc:
            raise HTTPException(400, str(exc))
        except Exception:
            logger.warning("tool allow rule create failed", exc_info=True)
            raise HTTPException(500, "Could not save the allow rule")

    @router.delete("/api/tool-allow-rules/{rule_id}")
    async def delete_tool_allow_rule(request: Request, rule_id: str) -> Dict[str, str]:
        owner = _allow_rule_owner(request)
        try:
            revoked = await asyncio.to_thread(tool_allow_rules.delete_rule, owner, rule_id)  # `B1580`
        except Exception:
            logger.warning("tool allow rule revoke failed", exc_info=True)
            raise HTTPException(500, "Could not revoke the allow rule")
        if not revoked:
            # 404 for another owner's rule as much as for one that never
            # existed, so this route cannot be used to probe which rule ids are
            # real.
            raise HTTPException(404, "Allow rule not found")
        return {"status": "revoked", "id": rule_id}

    # ------------------------------------------------------------------ #
    # P7-09 — the session-wide grant, listed and revocable.
    #
    # "Allow for this chat session" is the widest thing an approval card hands
    # out: it stops the gate asking for the rest of the conversation. Until this
    # row nothing listed one and nothing took one back — a person who clicked it
    # by mistake had no way to undo it short of starting a new chat, and no way
    # to find out they had clicked it at all.
    #
    # Same two doors and the same order as the allow rules above: `require_user`
    # first (a bearer token may not touch an owner's confirmation gate — `B70`),
    # then `_verify_session_owner`, which 404s another owner's chat rather than
    # confirming it exists.
    # ------------------------------------------------------------------ #

    def _grant_session(request: Request, session_id: str):
        require_user(request)
        _verify_session_owner(request, session_id)
        try:
            return session_manager.get_session(session_id)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)

    @router.get("/api/tool-approval-grants/{session_id}")
    async def list_tool_approval_grants(
        request: Request, session_id: str
    ) -> Dict[str, Any]:
        """Every session-wide grant this chat has given, live or revoked."""
        sess = _grant_session(request, session_id)
        return {"session_id": session_id, "grants": list_chat_session_grants(sess)}

    @router.delete("/api/tool-approval-grants/{session_id}")
    async def revoke_tool_approval_grants(
        request: Request, session_id: str
    ) -> Dict[str, Any]:
        """Take back every live session-wide grant in this chat.

        The whole chat rather than one card, because that is the unit the grant
        actually has: `_history_grants_chat_session_approval` stops at the first
        card it can verify, so leaving a second signed grant behind would revoke
        nothing a person could observe. A per-card door would be a control that
        reports success and changes nothing, which is the defect `P7-04` shipped
        and had to come back and fix.
        """
        sess = _grant_session(request, session_id)
        try:
            revoked = await asyncio.to_thread(revoke_chat_session_grants, sess)  # `B1580`
        except Exception:
            logger.warning("tool approval grant revoke failed", exc_info=True)
            raise HTTPException(500, "Could not revoke the session grant")
        return {
            "status": "revoked" if revoked else "nothing_to_revoke",
            "revoked": revoked,
            "grants": list_chat_session_grants(sess),
        }

    return router
