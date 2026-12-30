# SPDX-License-Identifier: AGPL-3.0-or-later
"""History routes — session history, truncation, fork, conversation topics."""

import asyncio
import json
import uuid
import logging
import re
from typing import Dict, Any, Optional

from fastapi import APIRouter, Depends, Request, HTTPException

from core.models import ChatMessage, is_unanswered_reply
from core.database import SessionLocal, ChatMessage as DbChatMessage, Session as DbSession
from core.label_stores import session_db as _session_db
from src.auth_helpers import effective_user, require_chat_api_token_scope
from src.chat_helpers import CHAT_GONE   # `B1216`
from src.tool_approval_scopes import sanitize_client_message_metadata
from src.agent_stops import RUN_KEYS, is_continue_prompt, merge_runs   # `B941`
from src.upload_handler import reserve_message_upload_references
from routes.session_routes import (
    _message_role,
    _message_text,
    _reject_compact_during_active_run,
    _verify_session_owner,
)

logger = logging.getLogger(__name__)

_HISTORY_INLINE_MEDIA_THRESHOLD = 200_000

#: `B1331`. What a delete that removed nothing says, instead of `"ok"`.
_NOTHING_NAMED_TO_DELETE = (
    "Nothing was deleted: no saved message was named. Reload the chat and try again.")
_NOTHING_TO_DELETE = (
    "Nothing was deleted: those messages are no longer in this chat. Reload it to see what is.")
_DATA_IMAGE_RE = re.compile(r"data:image/[^;,\"]+;base64,[A-Za-z0-9+/=\s]+")


def _history_display_content(content: Any) -> Any:
    """Return a lightweight browser-display copy of stored message content.

    Older multimodal user messages may be persisted as a JSON *string*
    containing image_url blocks with inline base64 image bytes. Those bytes are
    needed for model calls when the turn is first sent, but they should not be
    sent back through /api/history every time the user opens the chat. The
    attachment metadata already carries file ids/names for the UI cards.
    """
    if isinstance(content, list):
        text_parts = []
        omitted_media = 0
        for block in content:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "text":
                text = block.get("text")
                if isinstance(text, str) and text:
                    text_parts.append(text)
            elif block.get("type") in {"image_url", "input_image", "audio", "input_audio"}:
                omitted_media += 1
        text = "\n".join(text_parts).strip()
        if omitted_media and not text:
            return f"[{omitted_media} media attachment{'s' if omitted_media != 1 else ''} omitted from history view]"
        return text

    if not isinstance(content, str):
        return content
    if len(content) < _HISTORY_INLINE_MEDIA_THRESHOLD and "data:image/" not in content:
        return content

    stripped = content.lstrip()
    if stripped.startswith("["):
        try:
            blocks = json.loads(content)
        except (json.JSONDecodeError, TypeError, ValueError):
            blocks = None
        if isinstance(blocks, list):
            text_parts = []
            for block in blocks:
                if not isinstance(block, dict):
                    continue
                if block.get("type") == "text":
                    text = block.get("text")
                    if isinstance(text, str) and text:
                        text_parts.append(text)
            if text_parts:
                return "\n".join(text_parts).strip()

    if "data:image/" in content:
        return _DATA_IMAGE_RE.sub("[inline image omitted from history view]", content)
    return content


def _merge_continue_rows_to_delete(db_messages, db1, db2):
    """DB rows to delete when merging the last two assistant messages.

    Always the second assistant message (db2), plus ONLY the single
    intervening "continue" user message (the one carrying "previous response
    was interrupted") — matching the in-memory merge. The previous code
    deleted the whole index range between the two assistant rows, destroying
    any tool/system/user messages in between and desyncing the DB from the
    in-memory history.
    """
    to_delete = [db2]
    i1 = next((i for i, m in enumerate(db_messages) if m is db1), None)
    i2 = next((i for i, m in enumerate(db_messages) if m is db2), None)
    if i1 is not None and i2 is not None and i2 - 1 > i1:
        between = db_messages[i2 - 1]
        # `B941`: the step limit's Continue prompt too (`is_continue_prompt`).
        if getattr(between, "role", "") == "user" and is_continue_prompt(getattr(between, "content", "") or ""):
            to_delete.append(between)
    return to_delete


def _continue_prompt_between(messages, idx1: int, idx2: int) -> bool:
    """`B2016`. Whether ``messages[idx2]`` is a Continue's reply to
    ``messages[idx1]``: the message just before it, after the first reply, is
    a prompt a Continue sent (`is_continue_prompt`, which knows the step
    limit's as well as the interrupted reply's). Read as the merge reads a
    message: a ``ChatMessage``, a dict or a stored row."""
    if not (0 <= idx1 < idx2 - 1 and idx2 < len(messages)):
        return False
    between = messages[idx2 - 1]
    if isinstance(between, dict):
        role, content = between.get("role", ""), between.get("content", "")
    else:
        role, content = getattr(between, "role", ""), getattr(between, "content", "")
    return role == "user" and is_continue_prompt(content)


def _keep_count_through_message(history, msg_id) -> Optional[int]:
    """`B1986`. How many of ``history``'s rows a fork through the message
    ``msg_id`` copies: every row up to and including the one whose ``_db_id``
    it is. ``None`` when this chat holds no such row, and then nothing is
    forked."""
    wanted = str(msg_id or "").strip()
    if not wanted:
        return None
    for position, message in enumerate(history or []):
        metadata = getattr(message, "metadata", None)
        if metadata is None and isinstance(message, dict):
            metadata = message.get("metadata")
        if isinstance(metadata, dict) and str(metadata.get("_db_id") or "") == wanted:
            return position + 1
    return None


def _paused_at_approval(meta) -> bool:
    """A reply that stopped at an approval card and wrote nothing of its own:
    the card's question stood in for it (`P23-04`, CHAT-M-3). The same test
    the history renderer draws it by (`chatRenderer.js`, `pausedAtApproval`)."""
    if not isinstance(meta, dict):
        return False
    if any(str(t or "").strip() for t in (meta.get("round_texts") or [])):
        return False
    return any(isinstance(ev, dict) and isinstance(ev.get("ask_user"), dict)
               and ev["ask_user"].get("kind") == "tool_approval"
               for ev in (meta.get("tool_events") or []))


def _stoppable_reply(history) -> Any:
    """`B1247` (fx2-chat). The reply a Stop stopped: the last assistant
    message after the person's last message — and not one that paused at an
    approval card, which asked rather than stopped. ``None`` when there is none.

    It was the last assistant message, whichever. Measured on the showcase: an
    agent turn stopped before the run's own save had landed marked the reply
    that had paused at the card (the turn's only assistant message), and a turn
    stopped before its first word would mark the previous turn's finished
    reply. The run marks the reply it saves itself (``stopped``), so finding
    none here marks nothing.
    """
    for msg in reversed(history or []):
        role = msg.role if isinstance(msg, ChatMessage) else (msg.get("role") if isinstance(msg, dict) else None)
        if role == "user":
            return None
        if role != "assistant":
            continue
        meta = msg.metadata if isinstance(msg, ChatMessage) else msg.get("metadata")
        return None if _paused_at_approval(meta) else msg
    return None


def _is_agent_record(meta) -> bool:
    """A reply saved from an agent run's record: it has rounds to draw."""
    return isinstance(meta, dict) and bool(meta.get("round_texts") or meta.get("tool_events"))


def _merged_reply_metadata(meta1: dict, meta2: dict) -> dict:
    """`B941`. The metadata of a reply Continue joined to the one before it.

    Every key as it was — the second reply's where both have one — and, when
    both are agent runs, their rounds as one reply's (`merge_runs`): the
    continuation's numbered after the first run's, and the first run's own
    figures kept for its footer. The merge was `{**meta1, **meta2}`, which kept
    the continuation's rounds and none of the first run's, and kept the first
    run's stops and notes only when the continuation had none, placed by its
    round numbers against the continuation's rounds. The first run's step-limit
    note is not kept: Continue ▸ was that offer, and taking it removed the note.
    """
    merged = {**meta1, **meta2}
    # Continue joins the text, but each attempt still has its own receipt.
    # A stopped single-round reply can have no tool or round metadata at all.
    if "diagnostic_run_id" in meta1 or "prior_diagnostic_ids" in meta1:
        current = meta2.get("diagnostic_run_id")
        if not current:
            merged.pop("diagnostic_run_id", None)
        ids = []
        for record in (meta1, meta2):
            earlier = record.get("prior_diagnostic_ids")
            if isinstance(earlier, list):
                ids.extend(earlier)
            ids.append(record.get("diagnostic_run_id"))
        merged["prior_diagnostic_ids"] = list(dict.fromkeys(
            rid for rid in ids if isinstance(rid, str) and rid != current and re.fullmatch(r"[0-9a-f]{32}", rid)))
    if _is_agent_record(meta1) and _is_agent_record(meta2):
        first = dict(meta1)
        # Keep the ordered list once on the reply, outside the metrics.
        first.pop("prior_diagnostic_ids", None)
        first.pop("diagnostic_run_id", None)
        first["agent_notes"] = [note for note in meta1.get("agent_notes") or []
                                if not (isinstance(note, dict) and note.get("type") == "rounds_exhausted")]
        runs = merge_runs(first, meta2)
        for key in RUN_KEYS:
            merged.pop(key, None)
            if key in runs:
                merged[key] = runs[key]
    merged.pop('stopped', None)  # no longer stopped after continue
    return merged


def _cut_text_key(value: Any) -> str:
    """One spelling for comparing a bubble's words with a stored row's.

    The browser has the user's text as the bubble carries it — `dataset.raw`,
    or the rendered body with the `[N attachment(s)]` suffix taken off — and
    the row has whatever was persisted. Whitespace and length are where those
    two drift without disagreeing, so both sides are normalised the same way
    and only the first 400 characters are compared.
    """
    if not isinstance(value, str):
        value = "" if value is None else str(value)
    return " ".join(value.split())[:400]


def _resolve_user_message_cut(session, spec: Dict[str, Any]):
    """`B1323` (fx7-dup). A user message's identity -> a `keep_count`.

    `spec` is `{"index_from_end": n, "text": "..."}`: the n-th user message
    counting back from the newest one a reader can see, and what it says.
    Returns `(keep_count, None)`, or `(None, "<one sentence>")` when the
    session does not hold what the caller described — in which case nothing is
    cut. The index is read in the space the chat is *displayed* in, because
    that is the only space the browser can count: `/api/history` leaves a
    `hidden` compaction row out, so this skips those rows too, and then
    converts back to an index into the stored list, which is what
    `truncate_messages` slices.
    """
    try:
        index_from_end = int(spec.get("index_from_end"))
    except (TypeError, ValueError):
        return None, "That message could not be located in this chat."
    if index_from_end < 0:
        return None, "That message could not be located in this chat."

    history = list(getattr(session, "history", None) or [])
    user_positions = []
    for position, message in enumerate(history):
        metadata = getattr(message, "metadata", None)
        if metadata is None and isinstance(message, dict):
            metadata = message.get("metadata")
        if (metadata or {}).get("hidden"):
            continue
        if _message_role(message) == "user":
            user_positions.append(position)

    if index_from_end >= len(user_positions):
        return None, "That message is no longer in this chat — reload and try again."
    position = user_positions[len(user_positions) - 1 - index_from_end]

    expected = _cut_text_key(spec.get("text"))
    if expected:
        stored = _cut_text_key(_history_display_content(_message_text(history[position])))
        # Either may be the shorter of the two: the browser strips an
        # attachment suffix the row keeps, and the row may hold more than the
        # bubble drew. A prefix match in either direction is the same message;
        # anything else means the caller is counting a different chat.
        if not (stored.startswith(expected) or expected.startswith(stored)):
            return None, "This chat has changed since that message was drawn — reload and try again."

    return position, None


async def _json_object(request: Request) -> Dict[str, Any]:
    """`B1827`. The request's JSON body, which must be an object.

    A list, a string, a number or `null` went straight on and the first
    `body.get(...)` raised `AttributeError`; a body that was not JSON raised in
    `request.json()` itself. Both surfaced as a 500. They are the caller's
    mistake, so they are a 400 that says what the body must be.
    """
    try:
        body = await request.json()
    except ValueError:  # `json.JSONDecodeError`, or bytes that are not UTF-8
        raise HTTPException(400, "Request body must be valid JSON") from None
    if not isinstance(body, dict):
        raise HTTPException(400, "Request body must be a JSON object")
    return body


_DIGITS = re.compile(r"[0-9]+")


def _row_count(value: Any) -> int:
    """`B1827`. `keep_count` as what it has to be: a whole number of rows, 0 or more.

    It went to `truncate_messages` as it came, which slices the stored rows at
    it. JSON `false` passed its `keep_count < 0` check (`False < 0` is false)
    and sliced from row 0, deleting every message in the chat; `true` kept one
    row; a string, `null`, a list or an object raised inside it (a 500); and a
    fraction or a negative number answered 200 having cut nothing. Anything
    but a whole number of rows is now refused before anything is read or
    removed; a count written as digits (`"2"`) is one, as upstream keeps it.
    """
    if isinstance(value, str) and _DIGITS.fullmatch(value.strip()):
        value = int(value.strip())
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise HTTPException(400, "keep_count must be a whole number of messages, 0 or more")
    return value


def _last_request_breakdown(history) -> Optional[dict]:
    """The `context_breakdown` the most recent reply was sent with, or None.
    `B1731`: a compaction copies it onto its marker, so the wheel keeps
    counting the system prompt, tools and retrieved context the next request
    will carry, instead of drawing the chat alone until the next reply."""
    for m in reversed(list(history or [])):
        md = (m.get("metadata") if isinstance(m, dict) else getattr(m, "metadata", None)) or {}
        role = m.get("role") if isinstance(m, dict) else getattr(m, "role", "")
        if role == "assistant" and isinstance(md.get("context_breakdown"), dict):
            return md["context_breakdown"]
    return None


def _window_used_tokens(session) -> int:
    """What the wheel counts as used: the larger of the history's estimate and
    the breakdown's total (overhead from the last request + history now)."""
    from src.model_context import estimate_tokens
    from src.context_budget import session_context_breakdown
    messages = session.get_context_messages()
    used = int(estimate_tokens(messages))
    try:
        breakdown = session_context_breakdown(messages, _last_request_breakdown(session.history))
        return max(used, int(breakdown.get("total_tokens") or 0))
    except Exception:
        return used


def _stored_since(snapshot: list, current: list) -> list:
    """`B1961`. The messages stored after ``snapshot`` was read, when the chat
    (``current``) still begins with it. None when it was rewritten meanwhile:
    a compaction then writes what it wrote, as it always did."""
    current = list(current or [])
    if len(current) <= len(snapshot):
        return []

    def same(read, now) -> bool:
        if read is now:
            return True
        read_id = (getattr(read, "metadata", None) or {}).get("_db_id")
        return read_id is not None and read_id == (getattr(now, "metadata", None) or {}).get("_db_id")

    if not all(same(read, now) for read, now in zip(snapshot, current)):
        return []
    return current[len(snapshot):]


async def _wheel_window(request: Request, session, row) -> tuple:
    """`(window, context_length, known, mode, agent_budget)` — the window the
    context wheel draws a chat against, and how it got there.

    `B1731`: one answer for the wheel and for *Compact*, which sizes its cut to
    the same window the person is looking at.

    `P23-04` (PERF-M-14): one lookup gives the window and whether it was
    proven; the agent's budget reads the same answer rather than asking the
    endpoint again. `B1588`: on a worker thread — it reads the endpoint table,
    and may ask the server. `P23-04` (CHAT-M-4): the window the next request is
    held to. In Agent mode that is the loop's input budget — 6,000 tokens when
    the endpoint never said its window (#4122) — not the 128K fallback, which
    is what the wheel drew while the loop trimmed. The composer says which mode
    it is in; a caller that does not gets the chat's last mode.
    """
    from src.model_context import get_context_length_known
    ctx_len, window_known = await asyncio.to_thread(
        get_context_length_known, session.endpoint_url, session.model)
    ctx_len = int(ctx_len or 0)
    mode = str(request.query_params.get("mode") or "").strip().lower()
    if mode not in ("agent", "chat"):
        mode = "agent" if getattr(row, "mode", None) == "agent" else "chat"
    agent_budget = 0
    if mode == "agent":
        from src.context_budget import agent_input_budget
        from src.settings import get_setting
        # `B751`: the budget this person's runs are trimmed to — their
        # role's number when their role sets one.
        agent_budget = int(agent_input_budget(
            ctx_len if window_known else 0, get_setting,
            owner=effective_user(request) or None) or 0)
    window = min(ctx_len, agent_budget) if (agent_budget and ctx_len) else (agent_budget or ctx_len)
    return window, ctx_len, window_known, mode, agent_budget


def setup_history_routes(session_manager, upload_handler=None) -> APIRouter:
    # `B1817`. The chat scope, as on the chat and session routers (`B70`): this
    # router reads and rewrites the same conversations, so a token minted for
    # metrics or todos must not reach a chat through it either. A browser
    # session and the agent's loopback are not tokens and are not asked.
    router = APIRouter(
        tags=["history"],
        dependencies=[Depends(require_chat_api_token_scope)],
    )

    def _reserve_message_uploads(
        request: Request,
        content: Any,
        metadata: Any = None,
    ) -> None:
        try:
            missing_id = reserve_message_upload_references(
                upload_handler,
                effective_user(request),
                content,
                metadata,
            )
        except (TypeError, ValueError) as exc:
            raise HTTPException(400, "Invalid message attachment metadata") from exc
        if missing_id:
            raise HTTPException(
                409,
                f"Referenced upload is no longer available: {missing_id}",
            )

    def _with_authors(request: Request, history: list) -> list:
        """`B2562`. In a chat other people send to, each message someone
        else sent carries their name (``metadata.author``), so the owner's
        bubble reads who said it; *Former member* once their account is
        gone. A message without ``author_id`` is the reader's own."""
        from src.chat_participants import author_name
        me = effective_user(request)
        out = []
        for entry in history:
            meta = entry.get("metadata") or {}
            if meta.get("author_id"):
                entry = {**entry, "metadata": {**meta, "author": author_name(meta["author_id"], me)}}
            out.append(entry)
        return out

    def _with_current_upload_names(request: Request, history: list) -> list:
        """`B1001`. Each attachment named as its upload is named today.

        A message saved before `P21-03` carries `attachments[].name` as it was
        then — the ASCII fold, `Q3_Board_Pack_final_v2.pdf` — so its chip said
        that after every reload, and *open as document* from the chip titled
        the document `Q3_Board_Pack_final_v2`. The upload row behind it now
        answers with the person's name (`upload_display_name`, recovered from
        the `original_name` every row has carried), so the name is resolved
        here, on the way out, from the row:

        * the upload still indexed and the reader's own → the row's name;
        * the upload gone, another person's, or no handler → what was saved.

        Read-side only, on copies: neither the stored row nor the in-memory
        message (`msg.metadata` is handed out by reference in the branch
        below) is written, so a chat's history says on disk exactly what it
        said when it was saved (`Law 1`). The lookup writes nothing either
        (`UploadHandler.display_names_for`).
        """
        if upload_handler is None:
            return history
        ids = {
            str(att["id"])
            for entry in history
            if isinstance(entry.get("metadata"), dict)
            and isinstance(entry["metadata"].get("attachments"), list)
            for att in entry["metadata"]["attachments"]
            if isinstance(att, dict) and att.get("id")
        }
        if not ids:
            return history
        try:
            names = upload_handler.display_names_for(ids, owner=effective_user(request))
        except Exception as exc:  # the saved names are the honest fallback
            logger.warning("Could not resolve attachment names for history: %s", exc)
            return history
        out = []
        for entry in history:
            meta = entry.get("metadata")
            atts = meta.get("attachments") if isinstance(meta, dict) else None
            if not isinstance(atts, list) or not any(
                isinstance(a, dict) and names.get(str(a.get("id"))) not in (None, a.get("name"))
                for a in atts
            ):
                out.append(entry)
                continue
            renamed = [
                {**a, "name": names[str(a.get("id"))]}
                if isinstance(a, dict) and str(a.get("id")) in names else a
                for a in atts
            ]
            out.append({**entry, "metadata": {**meta, "attachments": renamed}})
        return out

    def _db_history_entry(m: DbChatMessage) -> Dict[str, Any]:
        entry = {"role": m.role, "content": _history_display_content(m.content)}
        meta = {}
        if m.meta_data:
            try:
                meta = json.loads(m.meta_data) or {}
            except (json.JSONDecodeError, ValueError):
                meta = {}
        if m.timestamp and "timestamp" not in meta:
            meta["timestamp"] = m.timestamp.isoformat() + "Z"
        # `B1331` (fx7-dup). The row's own id, as `_db_to_session` puts it on
        # the in-memory copy: the bubble's *Edit* and *Delete* name the row by
        # it (`data-db-id`). The paged branch below is the one the browser
        # reads (`?limit=24`), and its entries had none, so after a reload no
        # bubble could be edited and a delete removed bubbles and kept rows.
        # Set, not defaulted: a fork copies its source's metadata — `_db_id`
        # and all — into the rows it writes, and that id is not this row's.
        meta["_db_id"] = m.id
        entry["metadata"] = meta
        return entry

    def _hidden_row_ids(db, session_id: str) -> list:
        """`B1332`. The ids of a chat's rows nobody reads — a compaction's
        `hidden` summary, kept for the model. Found by a coarse text match the
        database can do, then confirmed on the parsed metadata, so no row whose
        metadata merely mentions the word is left out; there are one or two of
        these in a compacted chat, and none in any other."""
        out = []
        # `B2411`: a labeled chat's metadata is sealed, so the text match sees
        # ciphertext; its sealed rows come back in the same read and each is
        # opened, then checked the same way.
        from src.label_crypto import open_columns
        rows = []
        for row_id, raw, sealed in (
            db.query(DbChatMessage.id, DbChatMessage.meta_data, DbChatMessage.sealed)
            .filter(DbChatMessage.session_id == session_id,
                    DbChatMessage.meta_data.like('%"hidden"%') | DbChatMessage.sealed.is_(True))
            .all()
        ):
            if sealed:
                _content, raw = open_columns(db, session_id, row_id, None, raw, True)
            rows.append((row_id, raw))
        for row_id, raw in rows:
            try:
                meta = json.loads(raw) or {}
            except (json.JSONDecodeError, TypeError, ValueError):
                continue
            if isinstance(meta, dict) and meta.get("hidden"):
                out.append(row_id)
        return out

    def _stored_labels(session_id: str) -> list:
        """The labels the database holds for *session_id* (none for an
        unlabeled chat). Reads the database: call it off the event loop."""
        from src.label_policy import parse_set
        db = SessionLocal()
        try:
            row = db.query(DbSession.label_set).filter(DbSession.id == session_id).first()
        finally:
            db.close()
        return parse_set(row[0]) if row and row[0] else []

    def _keep_the_space_of(source_id: str, fork_id: str, owner) -> None:
        """`B2954`. A fork of a chat in an Apollo space is in that space: a copy
        outside an airgap would be a way out. Off the event loop."""
        from src.apollo.spaces import keep_chat_in, space_of_chat
        db = SessionLocal()
        try:
            keep_chat_in(db, fork_id, space_of_chat(db, owner, source_id))
            db.commit()
        finally:
            db.close()

    def _audit_labeled_open(request: Request, session_id: str) -> None:
        """`B2414`. Opening a labeled chat is an access the label audit
        records: who, which chat, which labels; never a word of it. A page
        further back in the same chat is the same opening."""
        db = SessionLocal()
        try:
            row = (db.query(DbSession.label_set, DbSession.owner)
                   .filter(DbSession.id == session_id).first())
        finally:
            db.close()
        if not row or not row[0]:
            return
        from src.events import record_label_audit
        from src.label_policy import parse_set
        try:
            actor = effective_user(request)
        except Exception:
            actor = None
        record_label_audit("open", owner=row[1], session_id=session_id,
                           labels=parse_set(row[0]), actor=actor or "local")

    @router.get("/api/history/{session_id}")
    def get_session_history(
        request: Request,
        session_id: str,
        limit: Optional[int] = None,
        offset: Optional[int] = None,
    ) -> Dict[str, Any]:
        _verify_session_owner(request, session_id)
        if offset is None:
            _audit_labeled_open(request, session_id)
        if limit is not None:
            page_limit = max(1, min(int(limit), 100))
            db = _session_db(session_id, SessionLocal)
            try:
                db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
                if db_session is None:
                    raise HTTPException(404, CHAT_GONE)

                # `B1332` (fx7-dup). The page is cut from the rows a reader can
                # see. `total` and the offset were counted over every row and
                # the page then dropped the `hidden` ones, so a compacted chat's
                # newest page came back a message short, `total` was one more
                # than anything would ever be drawn, and the older-page walk
                # (`sessions.js`, `offset - limit`) counted in a space the
                # browser never saw. `offset`, `total` and `has_more_*` are all
                # in the displayed space now — the one `_resolve_user_message_cut`
                # counts in too.
                visible = db.query(DbChatMessage).filter(DbChatMessage.session_id == session_id)
                hidden_ids = _hidden_row_ids(db, session_id)
                if hidden_ids:
                    visible = visible.filter(DbChatMessage.id.notin_(hidden_ids))
                total = visible.count()
                page_offset = int(offset) if offset is not None else max(total - page_limit, 0)
                page_offset = max(0, min(page_offset, total))
                # Keep display pagination page-scoped. ``get_session`` is the
                # full model-context hydration seam and must not be entered here.
                rows = (
                    visible
                    .order_by(DbChatMessage.timestamp)
                    .offset(page_offset)
                    .limit(page_limit)
                    .all()
                )
                history_dict = [_db_history_entry(m) for m in rows]
                return {
                    "history": _with_authors(request, _with_current_upload_names(request, history_dict)),
                    "model": db_session.model,
                    "endpoint_url": db_session.endpoint_url,
                    "name": db_session.name,
                    "offset": page_offset,
                    "limit": page_limit,
                    "total": total,
                    "has_more_before": page_offset > 0,
                    "has_more_after": page_offset + len(rows) < total,
                }
            finally:
                db.close()

        try:
            session = session_manager.get_session(session_id)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)

        history_dict = []
        for msg in session.history:
            if isinstance(msg, ChatMessage):
                # Skip hidden messages (e.g. compaction summaries for AI context)
                if msg.metadata and msg.metadata.get("hidden"):
                    continue
                entry = {"role": msg.role, "content": _history_display_content(msg.content)}
                if msg.metadata:
                    entry["metadata"] = msg.metadata
                history_dict.append(entry)
            elif isinstance(msg, dict):
                if msg.get("metadata", {}).get("hidden"):
                    continue
                entry = {
                    "role": msg.get("role", ""),
                    "content": _history_display_content(msg.get("content", "")),
                }
                if msg.get("metadata"):
                    entry["metadata"] = msg["metadata"]
                history_dict.append(entry)

        # Fallback: load from DB if in-memory renders empty. Display only —
        # get_session above is the hydration seam, so nothing here writes back
        # into session.history — rebuilding it from raw rows would overwrite
        # parsed multimodal content and the _db_id edit/delete keys it just set.
        if not history_dict:
            db = _session_db(session_id, SessionLocal)
            try:
                db_messages = (
                    db.query(DbChatMessage)
                    .filter(DbChatMessage.session_id == session_id)
                    .order_by(DbChatMessage.timestamp)
                    .all()
                )
                # Response excludes hidden messages, matching the in-memory path.
                history_dict = [
                    entry for entry in (_db_history_entry(m) for m in db_messages)
                    if not (entry.get("metadata") or {}).get("hidden")
                ]
            except Exception as e:
                logger.error(f"DB fallback failed for {session_id}: {e}")
            finally:
                db.close()

        return {
            "history": _with_authors(request, _with_current_upload_names(request, history_dict)),
            "model": session.model,
            "endpoint_url": session.endpoint_url,
            "name": session.name,
        }

    @router.post("/api/session/{session_id}/truncate")
    async def truncate_session(request: Request, session_id: str):
        """Cut a session's history back to a boundary.

        `B1323` (fx7-dup). `keep_count` is an index into **this session's
        stored rows**, and its callers in `static/js/chat.js` — edit a
        message, resend it, regenerate the reply — each counted `.msg` elements
        in `#chat-history` instead. Those are not the same number: measured on
        `3b40a4e`, an agent turn draws two `.msg` for one saved assistant row
        (`B1332`'s footer copy), a queued bubble is drawn with no row at all,
        the view holds one page of a longer chat (`B1331`), and a `hidden`
        compaction row is stored but never drawn. One bubble too many and the
        cut keeps the very message it was asked to drop, so the resend saves a
        second copy — which is how one typed message became two rows, two
        bubbles after a reload, and two copies in the prompt.

        So a caller now names the boundary the way the server can check it:
        `from_user_message` = which user message, counted back from the newest,
        and what it says. The server finds it among its own rows and refuses
        when it cannot (nothing is cut, and the caller sends nothing), rather
        than cutting at a number it has no way to verify. `keep_count` still
        works — it is the right shape for a caller that really does know the
        row index (`Law 1`).
        """
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await _json_object(request)   # `B1827`
            spec = body.get("from_user_message")
            if isinstance(spec, dict):
                try:
                    session = session_manager.get_session(session_id)
                except KeyError:
                    raise HTTPException(404, CHAT_GONE)
                keep_count, refusal = _resolve_user_message_cut(session, spec)
                if refusal:
                    # 409: the session is not in the state the caller described.
                    # Nothing is removed, so the caller must not send either.
                    raise HTTPException(409, refusal)
            elif "keep_count" in body:
                keep_count = _row_count(body["keep_count"])   # `B1827`
            else:
                raise HTTPException(400, "keep_count or from_user_message is required")
            result = session_manager.truncate_messages(session_id, keep_count)
            return {"status": "ok", "kept": keep_count, "truncated": result}
        except HTTPException:
            raise
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        except Exception as e:
            logger.error(f"Truncate error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/message")
    async def add_message(request: Request, session_id: str):
        """Add a message to a session (for slash command persistence)."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await _json_object(request)   # `B1828`, as the truncate route
            role = body.get("role", "assistant")
            content = body.get("content", "")
            # `B1828`. A row stored here goes into every later prompt with its
            # role as written (`Session.get_context_messages`), and
            # `_sanitize_llm_messages` passes any role and any content on. An
            # unknown role or content that is not text is refused by an
            # OpenAI-compatible provider, so one such row failed the chat on
            # every turn after it; a `system` row is an instruction nobody in
            # the chat wrote. The one caller, slash-command persistence, sends
            # a `user` or `assistant` string.
            if role not in ("user", "assistant"):
                raise HTTPException(400, "role must be 'user' or 'assistant'")
            if not content:
                raise HTTPException(400, "content is required")
            if not isinstance(content, str):
                raise HTTPException(400, "content must be a string")
            # `B1005`. The caller's blob, as `inject_messages` treats it (`B70`):
            # the keys only the server writes — an approval card, a grant, the
            # seal that a person said this — are dropped before it is stored.
            metadata = sanitize_client_message_metadata(body.get("metadata"))
            _reserve_message_uploads(request, content, metadata)
            msg = ChatMessage(role=role, content=content, metadata=metadata)
            session_manager.add_message(session_id, msg)
            return {"status": "ok"}
        except KeyError:
            raise HTTPException(404, CHAT_GONE)

    @router.post("/api/session/{session_id}/delete-messages")
    async def delete_messages(request: Request, session_id: str):
        """Delete specific messages by DB ID (or legacy index)."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await request.json()
            # `B1223`: the database work, off the event loop.
            def _off_the_loop():
                msg_ids = body.get("msg_ids", [])
                indices = body.get("indices")  # legacy fallback
                if not msg_ids and not indices:
                    # `B1331`. It answered `{"status": "ok", "deleted": 0}`, which
                    # reads as done to anything that does not count.
                    raise HTTPException(400, _NOTHING_NAMED_TO_DELETE)

                session = session_manager.get_session(session_id)
                db = _session_db(session_id, SessionLocal)
                try:
                    if msg_ids:
                        # New ID-based delete
                        deleted = 0
                        for mid in msg_ids:
                            db_msg = db.query(DbChatMessage).filter(
                                DbChatMessage.id == mid,
                                DbChatMessage.session_id == session_id,
                            ).first()
                            if db_msg:
                                db.delete(db_msg)
                                deleted += 1
                        if not deleted:
                            # `B1331`: none of the ids is a row of this chat, so
                            # nothing was removed, and the person is told that.
                            raise HTTPException(404, _NOTHING_TO_DELETE)

                        # Remove from in-memory history by matching _db_id
                        def _get_db_id(m):
                            meta = m.metadata if isinstance(m, ChatMessage) else (m.get('metadata') if isinstance(m, dict) else None)
                            return meta.get('_db_id') if isinstance(meta, dict) else None
                        session.history = [m for m in session.history if _get_db_id(m) not in msg_ids]
                    elif indices:
                        # Legacy index-based delete
                        indices = sorted(indices, reverse=True)
                        db_messages = db.query(DbChatMessage).filter(
                            DbChatMessage.session_id == session_id
                        ).order_by(DbChatMessage.timestamp).all()

                        deleted = 0
                        for idx in indices:
                            if 0 <= idx < len(db_messages):
                                db.delete(db_messages[idx])
                                deleted += 1
                            if 0 <= idx < len(session.history):
                                session.history.pop(idx)

                    session.message_count = len(session.history)
                    db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
                    if db_session:
                        db_session.message_count = len(session.history)
                        from datetime import datetime, timezone
                        db_session.updated_at = datetime.now(timezone.utc)

                    db.commit()
                    return {"status": "ok", "deleted": deleted}
                finally:
                    db.close()
            return await asyncio.to_thread(_off_the_loop)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Delete messages error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/edit-message")
    async def edit_message(request: Request, session_id: str):
        """Edit the content of a message by its database ID."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await request.json()
            # `B1223`: the database work, off the event loop.
            def _off_the_loop():
                msg_id = body.get("msg_id")
                content = body.get("content")
                if not msg_id or content is None:
                    raise HTTPException(400, "msg_id and content are required")

                _reserve_message_uploads(request, content)

                session = session_manager.get_session(session_id)
                db = _session_db(session_id, SessionLocal)
                try:
                    db_msg = db.query(DbChatMessage).filter(
                        DbChatMessage.id == msg_id,
                        DbChatMessage.session_id == session_id,
                    ).first()
                    if not db_msg:
                        raise HTTPException(404, "Message not found")

                    db_msg.content = content
                    meta = {}
                    if db_msg.meta_data:
                        try: meta = json.loads(db_msg.meta_data)
                        except (json.JSONDecodeError, ValueError): pass
                    meta['edited'] = True
                    db_msg.meta_data = json.dumps(meta)

                    # Update in-memory history by matching _db_id
                    for hmsg in session.history:
                        hmeta = hmsg.metadata if isinstance(hmsg, ChatMessage) else hmsg.get('metadata')
                        if isinstance(hmeta, dict) and hmeta.get('_db_id') == msg_id:
                            if isinstance(hmsg, ChatMessage):
                                hmsg.content = content
                                hmsg.metadata['edited'] = True
                            elif isinstance(hmsg, dict):
                                hmsg['content'] = content
                                hmsg['metadata']['edited'] = True
                            break

                    db.commit()
                    return {"status": "ok"}
                finally:
                    db.close()
            return await asyncio.to_thread(_off_the_loop)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Edit message error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/react")
    async def react_to_message(request: Request, session_id: str):
        """`B1736`. The person's emoji reaction on one of the model's replies,
        by the reply's database id; ``emoji: null`` takes it off. The model
        hears of it on its next turn (`src/message_reactions.reaction_note`)."""
        from src import message_reactions
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await request.json()
        except (json.JSONDecodeError, ValueError):
            raise HTTPException(400, "Send JSON: {\"msg_id\": …, \"emoji\": …}")
        if not isinstance(body, dict):
            raise HTTPException(400, "Send JSON: {\"msg_id\": …, \"emoji\": …}")
        msg_id = str(body.get("msg_id") or "").strip()
        raw = body.get("emoji")
        emoji = None if raw in (None, "") else message_reactions.normalize(raw)
        if not msg_id:
            raise HTTPException(400, "Name the reply to react to (msg_id).")
        if raw not in (None, "") and emoji is None:
            raise HTTPException(
                400, "Pick one of " + " ".join(message_reactions.USER_REACTIONS) + ".")

        def _off_the_loop():
            session = session_manager.get_session(session_id)
            db = _session_db(session_id, SessionLocal)
            try:
                row = db.query(DbChatMessage).filter(
                    DbChatMessage.id == msg_id,
                    DbChatMessage.session_id == session_id,
                ).first()
                if row is None:
                    raise HTTPException(404, "That reply is no longer in this chat. Reload it to see what is.")
                if row.role != "assistant":
                    raise HTTPException(400, "Reactions go on the model's replies.")
            finally:
                db.close()
            if not message_reactions.persist(session_id, msg_id, "user", emoji):
                raise HTTPException(500, "Could not save that reaction. Try again.")
            message_reactions.react_in_history(session.history, msg_id, "user", emoji)
            return {"status": "ok", "msg_id": msg_id, "emoji": emoji}

        try:
            return await asyncio.to_thread(_off_the_loop)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)

    @router.post("/api/session/{session_id}/mark-stopped")
    def mark_stopped(request: Request, session_id: str):
        """Mark the reply the person stopped as stopped (`_stoppable_reply`)."""
        _verify_session_owner(request, session_id)
        try:
            session = session_manager.get_session(session_id)
            msg = _stoppable_reply(session.history)
            if msg is None:
                return {"status": "ok", "marked": False}
            if isinstance(msg, ChatMessage):
                if not msg.metadata:
                    msg.metadata = {}
                meta_now = msg.metadata
            else:
                if 'metadata' not in msg:
                    msg['metadata'] = {}
                meta_now = msg['metadata']
            meta_now['stopped'] = True
            if not meta_now.get('model'):
                meta_now['model'] = session.model
            _db_id = meta_now.get('_db_id')
            # Also update in DB — the same row: by its id when the history has
            # it, else the last assistant row, which is the one found above.
            db = _session_db(session_id, SessionLocal)
            try:
                import json as _json
                _rows = db.query(DbChatMessage).filter(
                    DbChatMessage.session_id == session_id, DbChatMessage.role == 'assistant')
                if _db_id:
                    _rows = _rows.filter(DbChatMessage.id == _db_id)
                db_messages = _rows.order_by(DbChatMessage.timestamp.desc()).first()
                if db_messages:
                    meta = {}
                    if db_messages.meta_data:
                        try:
                            meta = _json.loads(db_messages.meta_data)
                        except (json.JSONDecodeError, ValueError):
                            pass
                    meta['stopped'] = True
                    if not meta.get('model'):
                        meta['model'] = session.model
                    db_messages.meta_data = _json.dumps(meta)
                    db.commit()
            finally:
                db.close()
            session_manager.save_sessions()
            return {"status": "ok"}
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        except Exception as e:
            logger.error(f"Mark stopped error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/update-last-meta")
    async def update_last_meta(request: Request, session_id: str):
        """Merge metadata into the last assistant message (e.g. save variants)."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await request.json()
            # `B1223`: the database work, off the event loop.
            def _off_the_loop():
                meta_update = body.get("metadata", {})
                session = session_manager.get_session(session_id)

                # Update in-memory
                for msg in reversed(session.history):
                    if (isinstance(msg, ChatMessage) and msg.role == 'assistant') or \
                       (isinstance(msg, dict) and msg.get('role') == 'assistant'):
                        if isinstance(msg, ChatMessage):
                            if not msg.metadata:
                                msg.metadata = {}
                            msg.metadata.update(meta_update)
                        else:
                            if 'metadata' not in msg:
                                msg['metadata'] = {}
                            msg['metadata'].update(meta_update)
                        break

                # Update in DB
                db = _session_db(session_id, SessionLocal)
                try:
                    import json as _json
                    db_msg = (
                        db.query(DbChatMessage)
                        .filter(DbChatMessage.session_id == session_id, DbChatMessage.role == 'assistant')
                        .order_by(DbChatMessage.timestamp.desc())
                        .first()
                    )
                    if db_msg:
                        meta = {}
                        if db_msg.meta_data:
                            try: meta = _json.loads(db_msg.meta_data)
                            except (json.JSONDecodeError, ValueError): pass
                        meta.update(meta_update)
                        db_msg.meta_data = _json.dumps(meta)
                        db.commit()
                finally:
                    db.close()
                session_manager.save_sessions()
                return {"status": "ok"}
            return await asyncio.to_thread(_off_the_loop)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        except Exception as e:
            logger.error(f"Update last meta error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/merge-last-assistant")
    async def merge_last_assistant(request: Request, session_id: str):
        """Merge the last two assistant messages into one (for continue)."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await request.json()
            # `B1223`: the database work, off the event loop.
            def _off_the_loop():
                separator = body.get("separator", "\n\n")
                session = session_manager.get_session(session_id)

                # Find last two assistant messages in-memory
                ai_indices = []
                for i, msg in enumerate(session.history):
                    role = msg.role if isinstance(msg, ChatMessage) else msg.get('role', '')
                    if role == 'assistant':
                        ai_indices.append(i)

                if len(ai_indices) < 2:
                    return {"status": "ok", "merged": False}

                idx1, idx2 = ai_indices[-2], ai_indices[-1]
                # `B2016`. Only a Continue's reply is joined to the reply before
                # it. The browser asks for this merge whenever a Continue's
                # stream ends cleanly, and a continuation can end with no reply
                # stored: an answer that only reasoned, an Incognito turn, a row
                # the database refused. The last two replies were then the
                # stopped one and the answer before it, and the stopped reply
                # was folded into that answer, leaving its question with none.
                if not _continue_prompt_between(session.history, idx1, idx2):
                    return {"status": "ok", "merged": False, "reason": "no_continue_marker"}
                msg1, msg2 = session.history[idx1], session.history[idx2]

                content1 = msg1.content if isinstance(msg1, ChatMessage) else msg1.get('content', '')
                content2 = msg2.content if isinstance(msg2, ChatMessage) else msg2.get('content', '')
                merged_content = content1 + separator + content2

                # Merge metadata (`B941`: an agent run's rounds as one reply's)
                meta1 = (msg1.metadata if isinstance(msg1, ChatMessage) else msg1.get('metadata')) or {}
                meta2 = (msg2.metadata if isinstance(msg2, ChatMessage) else msg2.get('metadata')) or {}
                merged_meta = _merged_reply_metadata(meta1, meta2)

                # Update first message, remove second
                if isinstance(msg1, ChatMessage):
                    msg1.content = merged_content
                    msg1.metadata = merged_meta
                else:
                    msg1['content'] = merged_content
                    msg1['metadata'] = merged_meta

                # Also remove the hidden "continue" user message between them if present
                # It's the message at idx2-1 if it's a user message with continue text
                remove_indices = [idx2]
                if idx2 - 1 > idx1:
                    between = session.history[idx2 - 1]
                    between_role = between.role if isinstance(between, ChatMessage) else between.get('role', '')
                    between_content = between.content if isinstance(between, ChatMessage) else between.get('content', '')
                    # `B941`: and the step limit's Continue prompt, which this
                    # left in place, drawn as a user bubble below the reply on
                    # every reload. One test for both paths (`is_continue_prompt`).
                    if between_role == 'user' and is_continue_prompt(between_content):
                        remove_indices.insert(0, idx2 - 1)

                for ri in sorted(remove_indices, reverse=True):
                    session.history.pop(ri)

                # Update DB
                db = _session_db(session_id, SessionLocal)
                try:
                    import json as _json
                    db_messages = (
                        db.query(DbChatMessage)
                        .filter(DbChatMessage.session_id == session_id)
                        .order_by(DbChatMessage.timestamp)
                        .all()
                    )
                    # Find last two assistant messages in DB
                    ai_db = [(i, m) for i, m in enumerate(db_messages) if m.role == 'assistant']
                    if len(ai_db) >= 2:
                        (i1, db1), (i2, db2) = ai_db[-2], ai_db[-1]
                        # `B2016`: the rows by the same rule. Memory can hold a
                        # continuation the database never stored (a refused
                        # insert is logged and rolled back), and then the last
                        # two rows were the answer before and the stopped reply:
                        # the answer's row took the continuation's words and the
                        # stopped reply's row was deleted.
                        if _continue_prompt_between(db_messages, i1, i2):
                            db1.content = merged_content
                            db1.meta_data = _json.dumps(merged_meta)

                            # Mirror the in-memory deletion: remove the second assistant
                            # message and ONLY the "continue" user message between them
                            # (not arbitrary tool/system/user rows). The old
                            # range-delete destroyed every row between the two assistant
                            # messages, desyncing the DB from the in-memory history.
                            for _row in _merge_continue_rows_to_delete(db_messages, db1, db2):
                                db.delete(_row)

                            db.commit()
                        else:
                            logger.warning(
                                "Merge %s: no Continue prompt stands between the last two stored "
                                "replies; the stored rows are left as they are", session_id)
                finally:
                    db.close()
                session_manager.save_sessions()
                return {"status": "ok", "merged": True}
            return await asyncio.to_thread(_off_the_loop)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        except Exception as e:
            logger.error(f"Merge assistant error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/fork")
    async def fork_session(request: Request, session_id: str):
        """Create a new session with messages copied up to keep_count, or
        through the message `through_msg_id` names (`B1986`)."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            body = await request.json()
            keep_count = body.get("keep_count", 0)

            # Get the source session. keep_count indexes into source.history,
            # so this must go through get_session — reading the cache directly
            # forks an empty transcript out of a metadata-only session after a
            # restart (display pagination no longer hydrates it).
            try:
                source = session_manager.get_session(session_id)
            except KeyError:
                raise HTTPException(404, CHAT_GONE)
            if not source:
                raise HTTPException(404, CHAT_GONE)

            # `B1986`. A message's Fork names its reply by the row's id. The
            # `keep_count` it sent was the bubble's place among the bubbles on
            # the page, which counts rows only while the whole chat is drawn
            # and no reply is drawn as two bubbles. `/fork N` sends a count,
            # and a count is answered as it always was (`Law 1`).
            through_msg_id = body.get("through_msg_id")
            if through_msg_id not in (None, ""):
                keep_count = _keep_count_through_message(source.history, through_msg_id)
                if keep_count is None:
                    raise HTTPException(404, "That message is no longer in this chat — reload and try again.")

            # Create new session
            new_id = str(uuid.uuid4())
            # `B1530`: a word, not U+2ADD. The glyph drew as a different mark
            # in each font that carried it (⫝ in the toast, ⤓ in the header),
            # and a name is shown in places that cannot draw an icon. "Fork: "
            # is what the agent's own fork (`manage_session`) already wrote, so
            # the two doors now name a fork one way; the client draws the mark
            # (`sessions.js` `forkTitle`, which still reads the old prefix).
            fork_name = f"Fork: {source.name}"
            # `B2427`. A fork of a labeled chat carries every one of its labels,
            # so the copy is sealed, kept apart and stored where the original
            # is; an unlabeled copy of a labeled chat would be a way out.
            fork_labels = await asyncio.to_thread(_stored_labels, session_id)
            from src.label_policy import LabelRefused
            label_kw = {"labels": fork_labels} if fork_labels else {}
            try:
                new_session = session_manager.create_session(
                    session_id=new_id,
                    name=fork_name,
                    endpoint_url=source.endpoint_url,
                    model=source.model,
                    rag=False,
                    owner=getattr(source, 'owner', None),
                    **label_kw,
                )
            except LabelRefused as e:
                raise HTTPException(400, f"This chat cannot be forked now: {e}")

            await asyncio.to_thread(_keep_the_space_of, session_id, new_id, getattr(source, "owner", None))

            # Copy messages up to keep_count
            msgs_to_copy = source.history[:keep_count]
            for msg in msgs_to_copy:
                # Copy the metadata dict. Sharing it would let the fork's
                # persistence (add_message -> _persist_message stamps
                # _db_id/timestamp onto the dict) mutate the SOURCE session's
                # in-memory messages, corrupting their _db_id and breaking
                # edit/delete-by-id on the original conversation.
                meta = dict(msg.metadata) if isinstance(msg.metadata, dict) else None
                new_session.add_message(ChatMessage(msg.role, msg.content, meta))
            try:
                from src.event_bus import fire_event
                fire_event("session_created", getattr(source, 'owner', None),
                           {"session_id": new_id, "name": fork_name})
            except Exception:
                logger.debug("session_created event dispatch failed", exc_info=True)

            return {
                "status": "ok",
                "id": new_id,
                "name": fork_name,
                "kept": len(msgs_to_copy),
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Fork error {session_id}: {e}")
            raise HTTPException(500, str(e))

    # (`B1453`: `GET /api/conversations/topics` was here with no caller in any
    # layer. `src/topic_analyzer.analyze_topics` stays, owner-scoped, though
    # nothing calls it: `B2161` — the memory extractor's fallback is
    # `MemoryManager.extract_memory_from_chat`, not this.)

    @router.get("/api/session/{session_id}/context")
    async def get_session_context_usage(request: Request, session_id: str) -> Dict[str, Any]:
        """Return an estimated whole-chat context usage for the session's model.

        Streaming footers report the prompt size for the last request. This
        endpoint estimates the persisted session context so the header can show
        when the whole chat is approaching compaction.

        `B1201`. It runs on every chat open and read the chat's row three
        times — the owner check, ``get_session``'s refresh, and (without
        ``?mode=``) ``get_session_mode``. The owner check's row is the one read
        now: the refresh is handed it, and the chat's last mode is its column.
        """
        row = await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            session = session_manager.get_session(session_id, row=row)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)

        try:
            from src.model_context import estimate_tokens

            messages = session.get_context_messages()
            used = int(estimate_tokens(messages))
            window, ctx_len, window_known, mode, agent_budget = await _wheel_window(
                request, session, row)
            pct = round((used / window) * 100, 1) if window else 0.0
            pct = max(0.0, min(100.0, pct))
            visible_messages = sum(
                1 for m in session.history
                if not (getattr(m, "metadata", None) or {}).get("hidden")
                and not is_unanswered_reply(m)   # `B1200`: no words, not a message
            )
            compacted_messages = sum(
                1 for m in session.history
                if (getattr(m, "metadata", None) or {}).get("compacted")
            )
            can_compact = used > 0
            # `B892`. What the window is spent on. The system prompt, tools,
            # skills, memory and retrieved context are read back from the last
            # reply's own measurement (they are assembled per request and never
            # stored in history); attachments and the conversation are measured
            # from history as it stands now, so a compaction shows at once.
            from src.context_budget import session_context_breakdown
            breakdown = session_context_breakdown(
                messages, _last_request_breakdown(session.history))
            window_used = max(used, int(breakdown.get("total_tokens") or 0))
            # `B2478`: what an admin set for this model (`B2476`, `B2477`),
            # for the panel's line. `settings_for` never raises.
            from src.model_settings import settings_for as _model_settings_for
            model_settings = await asyncio.to_thread(
                _model_settings_for, session.endpoint_url or "", session.model or "")
            breakdown["used_tokens"] = window_used
            breakdown["context_percent"] = (
                max(0.0, min(100.0, round((window_used / window) * 100, 1)))
                if window else 0.0
            )
            return {
                "session_id": session_id,
                "model": session.model,
                "endpoint_url": session.endpoint_url,
                "used_tokens": used,
                "context_length": ctx_len,
                # `P23-04` (CHAT-M-4): what the wheel is a share of, and why.
                "window_tokens": window,
                "window_known": bool(window_known),
                "mode": mode,
                "agent_budget": agent_budget,
                "context_percent": pct,
                "messages": visible_messages,
                "context_messages": len(messages),
                "compacted_messages": compacted_messages,
                "can_compact": can_compact,
                "should_compact": pct >= 70,
                "auto_compact_threshold": 85,
                "breakdown": breakdown,
                "model_settings": model_settings,
            }
        except Exception as e:
            logger.error(f"Context usage error {session_id}: {e}")
            raise HTTPException(500, str(e))

    @router.post("/api/session/{session_id}/compact")
    async def compact_session(request: Request, session_id: str):
        """Summarize a chat's older messages; keep a recent tail verbatim.

        `B1529`. One handler answers this path (`session_routes`' copy was
        shadowing this one): the summary is a `hidden` system row the model
        reads first, then a visible marker saying what happened, then the kept
        messages, written in that order through `replace_messages`; a chat too
        short to compact is refused in words; the response carries both shapes,
        `summarized`/`kept` (what `slashCommands.js` prints) and
        `before`/`after`/`message`.

        `B1731`. The cut is sized to the window the context wheel draws
        (`_wheel_window`, `?mode=` as the wheel asks it): the conversation is
        brought to about a tenth of it — a dense summary of everything older,
        written from the messages' full text with any earlier summary merged,
        plus the newest messages that still fit, word for word
        (`context_compactor.plan_chat_compaction`). The summary is asked of the
        utility model and then the chat's own, with the time a local reasoning
        model needs; when neither answers, Pantheon condenses the older messages
        itself and the response says so (`summarized_by`), rather than failing.
        """
        row = await asyncio.to_thread(_verify_session_owner, request, session_id)
        try:
            session = session_manager.get_session(session_id)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        _reject_compact_during_active_run(session_id)
        # The chat's owner's models write its summary — `session_routes`' rule,
        # which `tests/test_history_compact_tool_calls.py` drives — and the
        # caller's when a chat names nobody.
        owner = getattr(session, "owner", None) or effective_user(request)

        history = list(session.history or [])
        try:
            from src.endpoint_resolver import resolve_endpoint
            from src import context_compactor as cc

            window, _ctx_len, _known, _mode, _budget = await _wheel_window(request, session, row)
            plan = cc.plan_chat_compaction(history, window)
            if not plan["ok"]:
                raise HTTPException(400, plan["reason"])
            older, recent = plan["older"], plan["recent"]

            used_before = _window_used_tokens(session)
            last_request = _last_request_breakdown(history)
            pct_before = round((used_before / window) * 100, 1) if window else 0
            msg_count_before = len(history)

            util_url, util_model, util_headers = await asyncio.to_thread(resolve_endpoint, "utility", owner=owner or None)
            candidates = [(util_url, util_model, util_headers),
                          (session.endpoint_url, session.model, session.headers)]
            if not any(url and model for url, model, _h in candidates):
                raise HTTPException(400, "No model is set up to write the summary — choose "
                                         "a utility or chat model, then compact.")
            written = await cc.summarize_for_compaction(older, plan["summary_tokens"], candidates)
            summary = written["summary"]
            by_model = written["by_model"]
            summarized = sum(1 for m in older
                             if not cc.is_compaction_marker(m) and not cc.is_compaction_summary(m))

            # The row the model reads first. `B1731`: it says how it was made,
            # so a condensed one is never mistaken for the model's own summary.
            how = ("" if by_model else
                   " (condensed by Pantheon — no model wrote a summary)")
            system_summary = ChatMessage(
                role="system",
                content=f"{cc.SUMMARY_ROW_PREFIX} — {summarized} earlier messages were "
                        f"compacted{how}]\n\n{summary}",
                metadata={"compacted": True, "hidden": True,
                          "summarized_by": by_model or "pantheon"},
            )
            # Visible assistant message just shows stats. `B1214`: a chat is
            # a chat (`D-2026-10-03-01` §3). The browser finds this marker by
            # its `compacted` flag (`chatRenderer.js`, `compactMarkerIn`), not
            # by its words.
            marker = f"**Chat compacted** — {summarized} messages summarized, {len(recent)} kept."
            if not by_model:
                marker += " The model did not answer in time, so Pantheon condensed them itself."
            summary_msg = ChatMessage(
                role="assistant",
                content=marker,
                metadata={"compacted": True, "messages_removed": len(older),
                          **({"context_breakdown": last_request} if last_request else {})},
            )
            new_history = [system_summary, summary_msg] + list(recent)
            # `B1961`. A turn the person sent while the summary was being
            # written is newer than everything read above. It is kept, after
            # the kept messages, instead of going with the rows this rewrite
            # deletes.
            try:
                new_history += _stored_since(history, session_manager.get_session(session_id).history)
            except KeyError:
                pass

            # `B1506`. The stored order is the order in memory: the whole
            # history in one transaction, in order, through the seam
            # `context_compactor` persists through too.
            if not session_manager.replace_messages(session_id, new_history):
                raise HTTPException(500, "Could not save the compacted chat. Nothing was changed; try again.")
            logger.info(f"Compact: session {session_id} history now has {len(new_history)} messages "
                        f"(was {msg_count_before}); summary by {by_model or 'pantheon'}"
                        + ("" if by_model else f" ({written['why_not']})"))

            session_manager.save_sessions()

            used_after = _window_used_tokens(session)
            pct_after = round((used_after / window) * 100, 1) if window else 0

            return {
                "ok": True,
                "status": "ok",
                "summarized": summarized,
                "kept": len(recent),
                "message_count": len(new_history),
                "message": f"Compacted: {msg_count_before} msgs → {len(new_history)} msgs ({pct_before}% → {pct_after}%)",
                "before": pct_before,
                "after": pct_after,
                "chat_tokens_before": plan["chat_tokens"],
                "chat_tokens_after": sum(cc._row_tokens(m) for m in new_history),
                "window_tokens": window,
                "summarized_by": by_model or "pantheon",
                "model_error": None if by_model else written["why_not"],
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Manual compact error {session_id}: {e}", exc_info=True)
            raise HTTPException(500, "Compaction failed. Nothing was changed; try again.")

    return router
