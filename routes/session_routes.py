# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/session_routes.py
from src.owner_ids import owned as _owned  # `B2551`: account id first
import asyncio
import re
import html
import json
import uuid
from datetime import datetime
from fastapi import APIRouter, Form, HTTPException, Response, Request, Depends
from fastapi.responses import StreamingResponse
import logging

from core.session_manager import SessionManager
from core.models import ChatMessage
from src.request_models import SessionResponse
from core.database import Session as DbSession, SessionLocal, Document, GalleryImage, utcnow_naive
from src.auth_helpers import (
    effective_user,
    owner_filter,
    is_delegated_credential,
    request_is_a_person,
    require_chat_api_token_scope,
)
from src.session_actions import is_session_recently_active
from src.nobody_mode import NOBODY_SESSION_NAMES, is_nobody_session_name   # `B2097`
from src.chat_helpers import CHAT_GONE   # `B1216`
from src.upload_handler import reserve_message_upload_references
from src.tool_approval_scopes import sanitize_client_message_metadata
from src.env_flags import request_flag
from src.text_helpers import strip_closed_think_blocks


def _sanitize_export_filename(name: str) -> str:
    """Return a conservative filename safe for Content-Disposition."""
    name = name if isinstance(name, str) else ""
    name = re.sub(r"[^A-Za-z0-9._-]", "_", name)
    return name[:128]


# Blind-compare helper sessions are created with this name prefix. Their real
# model must never surface in the session list / sidebar — otherwise a blind
# comparison can be de-anonymized before the user votes (issue #1285).
COMPARE_SESSION_PREFIX = "[CMP] "


def _public_model(name: str, model: str) -> str:
    """Blank out the real model of blind-compare helper sessions so the
    session list can't be used to map a neutral pane label ("Model A") back
    to its model. The Compare UI tracks models client-side, so hiding it here
    costs the sidebar nothing. See issue #1285."""
    if (name or "").startswith(COMPARE_SESSION_PREFIX):
        return ""
    return model


def _content_to_text(content) -> str:
    """Flatten a message's content to plain text for text-based exports.

    History entries carry three shapes: a plain string, a multimodal list of
    content blocks (vision/image attachments), or None (assistant turns that
    persisted only native tool_calls). The txt/html/md exporters join and
    string-munge this value, so a list crashed the export (TypeError on join,
    AttributeError on .replace) and None rendered as the literal "None".
    Coerce to the text blocks, returning "" for anything without text.
    """
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "\n".join(
            b.get("text", "") for b in content
            if isinstance(b, dict) and b.get("text")
        )
    return ""


def _thinking_rounds(metadata: dict) -> list:
    """`B1321`. The reasoning a reply kept, one entry per agent round.

    A reply saves its reasoning the way `routes/chat_routes._thinking_record`
    writes it: ``round_thinking`` is each round's part in order, and
    ``thinking`` is the whole, the rounds joined by a blank line (a Chat-mode
    reply keeps only the whole). Read the rounds when there are any, else the
    whole as a single part — never both, or the export says the same reasoning
    twice (`Law 7`).
    """
    rounds = metadata.get("round_thinking")
    if isinstance(rounds, list):
        parts = [str(t or "").strip() for t in rounds]
        if any(parts):
            return [t for t in parts if t]
    whole = str(metadata.get("thinking") or "").strip()
    return [whole] if whole else []


def _tool_rows(metadata: dict) -> list:
    """`B1321`. The tool calls a reply ran, as the browser was shown them.

    ``tool_events`` holds what `routes/chat_routes._shown_tool_row` kept per
    call: the tool's name, the round it ran in, the command, and its output —
    merged in ``output``, split into ``stdout``/``stderr`` where the loop had
    both (`agentThread.toolOutputPanesHtml` reads the same three). A refused
    call carries ``blocked`` with the refusal as its output (`P4-20`), and a
    call that asked for an approval and never ran carries ``ask_user``.
    """
    events = metadata.get("tool_events")
    if not isinstance(events, list):
        return []
    rows = []
    for event in events:
        if not isinstance(event, dict):
            continue
        stderr = event.get("stderr") if isinstance(event.get("stderr"), str) else ""
        stdout = event.get("stdout") if isinstance(event.get("stdout"), str) else ""
        merged = event.get("output") if isinstance(event.get("output"), str) else ""
        primary = stdout if (stderr.strip() and stdout) else merged
        exit_code = event.get("exit_code")
        if event.get("blocked"):
            status = "refused"
        elif exit_code not in (0, None):
            status = "failed"
        else:
            status = "done"
        ask = event.get("ask_user")
        if isinstance(ask, dict) and not ask.get("resolved"):
            status = "waiting for approval"
        rows.append({
            "tool": str(event.get("tool") or "tool"),
            "round": event.get("round"),
            "status": status,
            "exit_code": exit_code,
            "command": str(event.get("full_command") or event.get("command") or ""),
            "output": primary or "",
            "stderr": stderr,
        })
    return rows


def _transcript_entries(session):
    """`B1321`. One entry per saved message — role, text, reasoning, tools.

    The one reader every export format shares (`Law 7`). It is a generator, so
    a format writes a message and lets it go rather than joining the whole
    conversation into a second copy in memory before the first byte leaves.
    """
    for message in getattr(session, "history", None) or []:
        metadata = _message_metadata(message)
        if metadata.get("hidden"):
            # A compaction summary is context for the model, never a turn the
            # person had — the chat does not draw it either (`history_routes`).
            continue
        yield {
            "role": _message_role(message),
            "text": _message_text(message),
            "thinking": _thinking_rounds(metadata),
            "tools": _tool_rows(metadata),
            "model": str(metadata.get("model") or ""),
            "timestamp": str(metadata.get("timestamp") or ""),
            "stopped": bool(metadata.get("stopped")),
        }


def _message_role(message) -> str:
    if isinstance(message, ChatMessage):
        return message.role or ""
    if isinstance(message, dict):
        return message.get("role", "") or ""
    return getattr(message, "role", "") or ""


def _message_text(message) -> str:
    if isinstance(message, ChatMessage):
        content = message.content
    elif isinstance(message, dict):
        content = message.get("content")
    else:
        content = getattr(message, "content", None)
    return _content_to_text(content)


def _message_metadata(message) -> dict:
    if isinstance(message, ChatMessage):
        metadata = message.metadata
    elif isinstance(message, dict):
        metadata = message.get("metadata")
    else:
        metadata = getattr(message, "metadata", None)
    return metadata if isinstance(metadata, dict) else {}


def _reject_compact_during_active_run(session_id: str) -> None:
    from src import agent_runs
    if agent_runs.is_active(session_id):
        raise HTTPException(409, "Wait for the reply to finish, then compact.")


def _every_listed_chat(session_manager, user, *, page_size: int = 200) -> list:
    """`B1224` (fx-ops). Every chat the sidebar lists for `user`, newest first,
    read page by page from the database (`SessionManager.list_page`).

    Tidy read `get_sessions_for_user`, which filters the boot cache — the 100
    most recently used chats **of every owner** — so on a shared install a
    person whose chats were older than someone else's last 100 got an empty
    Tidy. A chat the first page carries out of order (pinned, or in a folder)
    is not counted twice when its own page comes round.
    """
    out, seen, offset = [], set(), 0
    while True:
        page, has_more = session_manager.list_page(user, limit=page_size, offset=offset)
        for chat in page:
            if chat.id not in seen:
                seen.add(chat.id)
                out.append(chat)
        if not has_more:
            return out
        offset += page_size


def _verify_session_owner(request: Request, session_id: str, session_manager=None):
    """Verify the current user owns the session.

    Authenticated requests must match the stored DB or in-memory owner. A
    request with no person on it is refused: there is always authentication
    (`D-2026-10-07-02` §2), so the auth-off install that once skipped the owner
    comparison is not a configuration any more.

    Returns the chat's row (its columns loaded, the database session closed),
    or ``None`` for an in-memory ghost. `B1201`: the check reads the whole row
    rather than its owner, for the same one statement, so a route that goes on
    to read the chat hands it to ``SessionManager.get_session(row=...)`` instead
    of reading the row again. Callers that only needed the check ignore it.
    """
    user = effective_user(request)
    if not user:
        raise HTTPException(401, "Authentication required")
    db = SessionLocal()
    try:
        row = db.query(DbSession).filter(DbSession.id == session_id).first()
    finally:
        db.close()
    if row is not None:
        # `B2551`: the owner's account id first, the name where it has none.
        from src.owner_ids import owns
        if user and not owns(row, user):
            raise HTTPException(404, CHAT_GONE)
        return row
    # No DB row — allow the caller to act on an in-memory ghost they own.
    if session_manager is not None:
        ghost = getattr(session_manager, "sessions", {}).get(session_id)
        if ghost is not None and (not user or getattr(ghost, "owner", None) == user):
            return None
    raise HTTPException(404, CHAT_GONE)

logger = logging.getLogger(__name__)


def _current_user_is_admin(request: Request, user: str | None) -> bool:
    # B70. The token's owner is an admin by construction, which is precisely
    # the inference that must not be made about the credential they handed out.
    if is_delegated_credential(request):
        return False
    if not user:
        return False
    auth_mgr = getattr(request.app.state, "auth_manager", None)
    is_admin = getattr(auth_mgr, "is_admin", None)
    if not callable(is_admin):
        return False
    try:
        return bool(is_admin(user))
    except Exception:
        return False


def _reject_raw_endpoint_url_for_non_admin(
    request: Request,
    user: str | None,
    endpoint_id: str | None,
    endpoint_url: str | None,
) -> None:
    """Require registered endpoints for signed-in non-admin session changes."""
    if endpoint_id and endpoint_id.strip():
        return
    if not endpoint_url:
        return
    # Raw URLs make the server dial whatever host the request supplies. For
    # non-admin users, require a saved endpoint row so normal owner scoping and
    # endpoint validation have already happened.
    if user and not _current_user_is_admin(request, user):
        raise HTTPException(403, "Choose a registered model endpoint")


def _persist_session_headers(session_id: str, headers: dict | None) -> None:
    """Persist endpoint auth headers for DB-backed session metadata."""
    db = SessionLocal()
    try:
        db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
        if db_session:
            db_session.headers = headers or {}
            db_session.updated_at = utcnow_naive()
            db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


_HIDDEN_SYSTEM_SESSION_NAMES = {
    # `B1215`. The built-in was renamed "Chats Tidy"; a chat its old name
    # made is still hidden (`Law 1`), and one its new name makes is too.
    "[Task] Chats Tidy",
    "[Task] Chat Sessions Tidy",
    "[Task] Documents Tidy",
    "[Task] Memory Tidy",
    "[Task] Research Tidy",
    "[Task] Email Mark Boundaries",
    "[Task] Email Tags",
    "[Task] Skills Audit",
}


def _pick_endpoint_for_sort(owner=None):
    """Pick model endpoint for auto-sort LLM call — uses utility endpoint setting, falls back to default."""
    from src.endpoint_resolver import resolve_endpoint
    # Try utility endpoint first (what the user configured for background tasks)
    url, model, headers = resolve_endpoint("utility", owner=owner)
    if url and model:
        return url, model, headers
    # Fall back to task endpoint
    try:
        from src.task_endpoint import resolve_task_endpoint
        url, model, headers = resolve_task_endpoint(owner=owner)
        if url and model:
            return url, model, headers
    except Exception:
        pass
    # Fall back to default
    url, model, headers = resolve_endpoint("default", owner=owner)
    if url and model:
        return url, model, headers
    return None, None, None

def setup_session_routes(
    session_manager: SessionManager,
    config: dict,
    webhook_manager=None,
    upload_handler=None,
):
    """Setup session routes with the provided manager and config"""
    # B53. This `APIRouter` used to be a module global, decorated by this
    # function and returned. Calling the function twice therefore registered
    # every route twice on one router, and FastAPI dispatches to the first
    # match — so the second call's handlers, and the manager they close over,
    # were silently ignored while the call appeared to succeed. Production
    # calls it once, so nothing was broken; two test files that each build a
    # router were not, and the suite's green depended on which ran first.
    # B70. Same scope gate as the chat surface: a token reaching session
    # history and options is reaching the same conversation from the other
    # side, so requiring `chat` on one and not the other is a door and a wall.
    router = APIRouter(
        prefix="/api",
        tags=["sessions"],
        dependencies=[Depends(require_chat_api_token_scope)],
    )

    REQUEST_TIMEOUT = config.get("REQUEST_TIMEOUT", 20)
    SESSION_MODEL_VALIDATION_TIMEOUT = min(float(REQUEST_TIMEOUT or 20), 3.0)
    
    # `P23-07` (`PERF-M-5`). How many chats the sidebar asks for by default, and
    # the most one request may ask for. "Show older" asks for the next hundred.
    SESSION_PAGE = 100
    SESSION_PAGE_MAX = 5000

    @router.get("/sessions")
    def list_sessions(request: Request, response: Response = None, limit: int = SESSION_PAGE, offset: int = 0):
        user = effective_user(request)
        active_incognito_id = str(request.query_params.get("active_incognito_id") or "").strip()
        # Lazy purge: incognito sessions are ephemeral by design — wipe leftovers
        # from the DB and session_manager so they vanish on the next page refresh.
        # BUT: skip sessions that were created within the last 10 minutes.
        # Without that guard, the purge nukes the active "Nobody" session on the
        # very first /api/sessions call after creation, killing the in-flight
        # chat. The frontend's own _cleanupIncognitoSessions handler knows which
        # session is current and won't delete the live one — this server-side
        # purge exists only to catch ghosts the frontend missed (tab close,
        # crash). Only clean up rows old enough to be definitely orphaned.
        try:
            from datetime import timedelta as _td
            _cutoff = utcnow_naive() - _td(minutes=10)
            _purge_db = SessionLocal()
            try:
                from src.nobody_mode import forget_session as _forget   # `B2097`
                _ghosts = _purge_db.query(DbSession).filter(
                    DbSession.name.in_(NOBODY_SESSION_NAMES),
                    DbSession.created_at < _cutoff,
                ).all()
                for _g in _ghosts:
                    if active_incognito_id and _g.id == active_incognito_id:
                        continue
                    _forget(_purge_db, _g.id)   # with its pictures and documents
                    _purge_db.delete(_g)
                    if hasattr(session_manager, "delete_session"):
                        try:
                            session_manager.delete_session(_g.id)
                        except Exception:
                            # `P3-17`: evicting an in-memory cache entry for a
                            # row this loop has already deleted. The database
                            # is the source of truth and the cache is rebuilt
                            # from it.
                            pass
                if _ghosts:
                    _purge_db.commit()
            finally:
                _purge_db.close()
        except Exception:
            pass
        # `P23-07` (`PERF-M-5`): the person's own chats, paged in the query —
        # not the newest 100 of everyone's, cut before the owner filter.
        page, has_more = session_manager.list_page(
            user, limit=max(1, min(int(limit), SESSION_PAGE_MAX)), offset=offset,
            hidden_names=(*NOBODY_SESSION_NAMES, *_HIDDEN_SYSTEM_SESSION_NAMES))
        if has_more and response is not None:
            response.headers["X-More-Chats"] = "1"
        # Fetch folder info from DB for each session
        db = SessionLocal()
        try:
            folder_map = {}
            token_map = {}
            important_map = {}
            created_map = {}
            updated_map = {}
            last_msg_map = {}
            mode_map = {}
            msg_count_map = {}
            q = db.query(DbSession.id, DbSession.folder, DbSession.total_input_tokens, DbSession.total_output_tokens, DbSession.is_important, DbSession.created_at, DbSession.updated_at, DbSession.last_message_at, DbSession.mode, DbSession.message_count).filter(DbSession.archived == False)
            q = owner_filter(q, DbSession, user)
            rows = q.all()
            for row in rows:
                folder_map[row.id] = row.folder
                token_map[row.id] = (row.total_input_tokens or 0) + (row.total_output_tokens or 0)
                important_map[row.id] = row.is_important or False
                created_map[row.id] = row.created_at.isoformat() if row.created_at else None
                updated_map[row.id] = row.updated_at.isoformat() if row.updated_at else None
                # Fall back to updated_at then created_at so sessions that
                # predate the column (or have no messages) still sort sanely.
                last_msg_map[row.id] = (
                    row.last_message_at.isoformat() if row.last_message_at
                    else (row.updated_at.isoformat() if row.updated_at
                          else (row.created_at.isoformat() if row.created_at else None))
                )
                mode_map[row.id] = row.mode
                msg_count_map[row.id] = row.message_count or 0
            # Sessions with active documents that have content
            from sqlalchemy import func
            doc_session_ids = set(
                r[0] for r in owner_filter(
                    db.query(Document.session_id)
                    .filter(Document.is_active == True,
                            Document.current_content != None,
                            func.trim(Document.current_content) != ""),
                    Document, user)
                .distinct().all()
            )
            img_session_ids = set(
                r[0] for r in owner_filter(
                    db.query(GalleryImage.session_id)
                    .filter(GalleryImage.session_id != None),
                    GalleryImage, user)
                .distinct().all()
            )
            # `B2405`: each chat's tags, for its chips and "By tag".
            from src.chat_tags import tags_for as _tags_for
            tag_map = _tags_for(db, user, [s.id for s in page])
            # `B2411`: each labeled chat's labels, shown with its title.
            from src.chat_labels import describe_many as _describe_labels
            label_info = _describe_labels(db, [getattr(s, "label_set", None) for s in page])
            # `B2422`: which of them the model put on, for the banner's undo.
            from core.database import SessionLabel as _SessionLabel
            _labeled_ids = [s.id for s in page if getattr(s, "label_set", None)]
            by_model: dict = {}
            if _labeled_ids:
                for _sid, _key in (db.query(_SessionLabel.session_id, _SessionLabel.label)
                                   .filter(_SessionLabel.session_id.in_(_labeled_ids),
                                           _SessionLabel.set_by.like("model%")).all()):
                    by_model.setdefault(_sid, []).append(_key)
        finally:
            db.close()
        # `B2516`: whether a title is being made for the chat now, so the page
        # keeps looking for it past its usual looks.
        from routes.chat_helpers import naming_now

        sessions = [{"id": s.id, "name": s.name, "model": _public_model(s.name, s.model),
                     "endpoint_url": s.endpoint_url, "rag": s.rag,
                     "archived": s.archived, "folder": folder_map.get(s.id),
                     "total_tokens": token_map.get(s.id, 0),
                     "is_important": important_map.get(s.id, False),
                     "created_at": created_map.get(s.id),
                     "updated_at": updated_map.get(s.id),
                     "last_message_at": last_msg_map.get(s.id),
                     "has_documents": s.id in doc_session_ids,
                     "has_images": s.id in img_session_ids,
                     "mode": mode_map.get(s.id),
                     "message_count": msg_count_map.get(s.id, 0),
                     "tags": tag_map.get(s.id, []),
                     "naming": naming_now(s.id),
                     "labels": label_info.get(getattr(s, "label_set", None) or ""),
                     **({"labels_by_model": sorted(by_model[s.id])} if s.id in by_model else {})}
                    for s in page
                    if not s.archived
                    and (s.name or "").strip() not in NOBODY_SESSION_NAMES
                    and (s.name or "").strip() not in _HIDDEN_SYSTEM_SESSION_NAMES]

        return sessions
    
    @router.post("/session", response_model=SessionResponse)
    def create_session(
        request: Request,
        name: str = Form(""),
        endpoint_url: str = Form(""),
        model: str = Form(""),
        rag: str = Form(None),
        skip_validation: str = Form(None),
        api_key: str = Form(""),
        endpoint_id: str = Form(""),
        labels: str = Form(""),
    ):
        skip_val = request_flag(skip_validation)  # `B97`
        user = effective_user(request)
        # `B2411`. Labels asked for are checked before anything else, so a
        # refused label makes no chat at all.
        from src import label_policy as _lp
        wanted_labels = _lp.parse_requested(labels)
        if wanted_labels:
            _ldb = SessionLocal()
            try:
                _lp.usable_labels(_ldb, wanted_labels)
            except _lp.LabelRefused as refused:
                raise HTTPException(400, str(refused))
            finally:
                _ldb.close()
        endpoint_api_key = ""
        endpoint_base_url = ""
        _reject_raw_endpoint_url_for_non_admin(request, user, endpoint_id, endpoint_url)
        if endpoint_id and endpoint_id.strip():
            from core.database import ModelEndpoint
            from src.auth_helpers import owner_filter
            from src.endpoint_resolver import build_chat_url, normalize_base
            _db = SessionLocal()
            try:
                q = _db.query(ModelEndpoint).filter(
                    ModelEndpoint.id == endpoint_id.strip(),
                    ModelEndpoint.is_enabled == True,
                )
                if user:
                    q = owner_filter(q, ModelEndpoint, user)
                endpoint_row = q.first()
                if not endpoint_row:
                    raise HTTPException(400, "Model endpoint no longer exists")
                endpoint_base_url = endpoint_row.base_url or ""
                endpoint_api_key = endpoint_row.api_key or ""
                endpoint_url = build_chat_url(normalize_base(endpoint_base_url))
            finally:
                _db.close()

        if not endpoint_url and not skip_val:
            raise HTTPException(400, "endpoint_url is required (choose from /api/models)")

        model_to_use = model
        request_api_key = api_key.strip() if api_key else ""
        effective_api_key = request_api_key or endpoint_api_key
        validation_headers = None
        if effective_api_key:
            from src.endpoint_resolver import build_headers
            validation_headers = build_headers(effective_api_key, endpoint_base_url or endpoint_url)

        if skip_val:
            # skip_validation = trust the caller and do NOT probe /v1/models.
            # Used for custom endpoints AND for bare placeholder sessions with no
            # model at all (e.g. an email reply draft just needs a session to live
            # in). Probing here was 400-ing those with "Cannot reach /v1/models".
            pass
        elif not model_to_use:
            from src.llm_core import list_model_ids
            ids = list_model_ids(
                endpoint_url,
                timeout=SESSION_MODEL_VALIDATION_TIMEOUT,
                headers=validation_headers,
                owner=user,
                endpoint_id=endpoint_id.strip() if endpoint_id else None,
            )
            if not ids:
                raise HTTPException(400, "Cannot reach /v1/models")
            # Default to the first CHAT model — endpoints often list embedding/
            # tts/whisper models first (e.g. text-embedding-ada-002), which
            # can't hold a conversation.
            _NON_CHAT = ("text-embedding", "embedding", "tts-", "whisper",
                         "text-moderation", "moderation-", "dall-e", "rerank")
            chat_ids = [m for m in ids if not any(p in m.lower() for p in _NON_CHAT)]
            model_to_use = (chat_ids or ids)[0]
        else:
            from src.llm_core import list_model_ids
            import os as _os
            req_base = _os.path.basename(model_to_use.rstrip("/"))
            avail = list_model_ids(
                endpoint_url,
                timeout=SESSION_MODEL_VALIDATION_TIMEOUT,
                headers=validation_headers,
                owner=user,
                endpoint_id=endpoint_id.strip() if endpoint_id else None,
            )
            if not avail:
                raise HTTPException(400, "Cannot reach /v1/models")
            if model_to_use not in avail:
                found = None
                for a in avail:
                    if _os.path.basename(a.rstrip("/")) == req_base:
                        found = a
                        break
                if not found:
                    raise HTTPException(400,
                                        f"Model not found at server. Available: {', '.join(avail)}")
                model_to_use = found
        
        sid = str(uuid.uuid4())
        user = effective_user(request)
        try:
            session = session_manager.create_session(
                session_id=sid,
                name=name or "",
                endpoint_url=endpoint_url or "",
                model=model_to_use,
                rag=request_flag(rag),  # `B97`
                owner=user,
                labels=wanted_labels or None,
            )
        except _lp.LabelRefused as refused:
            raise HTTPException(400, str(refused))
        labeled = bool(getattr(session, "label_set", None))
        # Set auth headers for custom API-key endpoints
        resolved_key = request_api_key
        resolved_base = endpoint_url
        if not resolved_key and endpoint_api_key:
            resolved_key = endpoint_api_key
            resolved_base = endpoint_base_url
        if resolved_key:
            from src.endpoint_resolver import build_headers
            session.headers = build_headers(resolved_key, resolved_base)
            _persist_session_headers(sid, session.headers)
        # Fire webhook (sync-safe). `B2411`: a labeled chat leaves no trace on
        # a webhook or an automation trigger (its policy has webhooks off).
        if webhook_manager and not labeled:
            webhook_manager.fire_and_forget("session.created", {
                "session_id": sid, "name": session.name, "model": model_to_use,
            }, owner=user)
        # Fire event for automation tasks
        if not labeled:
            from src.event_bus import fire_event
            fire_event("session_created", user,
                       {"session_id": sid, "name": session.name})
        return SessionResponse(
            id=sid,
            name=session.name,
            model=model_to_use,
            rag=request_flag(rag),  # `B97`
            archived=False,
            label_set=getattr(session, "label_set", None) or None,
        )    
    @router.patch("/session/{sid}")
    def rename_session(
        request: Request, sid: str,
        name: str = Form(None), folder: str = Form(None),
        model: str = Form(None), endpoint_url: str = Form(None),
        endpoint_id: str = Form(None),
    ):
        _verify_session_owner(request, sid)
        try:
            session = session_manager.get_session(sid)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        result = {"id": sid}
        if name is not None:
            if is_nobody_session_name(name):
                # `B2562`. A Nobody chat keeps nothing, and other people read
                # this one (C17).
                from src.chat_participants import shared_now
                if shared_now(sid):
                    raise HTTPException(409, "Other people are in this chat, so it can't become a Nobody "
                                             "chat. Take them out of it first.")
            session_manager.update_session_name(sid, name)
            result["name"] = name
        # Update folder assignment
        if folder is not None:
            db = SessionLocal()
            try:
                db_session = db.query(DbSession).filter(DbSession.id == sid).first()
                if db_session:
                    db_session.folder = folder if folder else None
                    db_session.updated_at = utcnow_naive()
                    db.commit()
                    result["folder"] = folder if folder else None
            finally:
                db.close()
        # Switch model/endpoint mid-session
        if model is not None and endpoint_url is not None:
            user = effective_user(request)
            _reject_raw_endpoint_url_for_non_admin(request, user, endpoint_id, endpoint_url)
            endpoint_api_key = ""
            endpoint_base_url = ""
            if endpoint_id:
                from core.database import ModelEndpoint
                from src.auth_helpers import owner_filter
                from src.endpoint_resolver import build_chat_url, normalize_base
                _db = SessionLocal()
                try:
                    q = _db.query(ModelEndpoint).filter(
                        ModelEndpoint.id == endpoint_id,
                        ModelEndpoint.is_enabled == True,
                    )
                    if user:
                        q = owner_filter(q, ModelEndpoint, user)
                    ep = q.first()
                    if not ep:
                        raise HTTPException(400, "Model endpoint no longer exists")
                    endpoint_base_url = ep.base_url or ""
                    endpoint_api_key = ep.api_key or ""
                    endpoint_url = build_chat_url(normalize_base(endpoint_base_url))
                finally:
                    _db.close()
            session.model = model
            session.endpoint_url = endpoint_url
            # Update auth headers from the endpoint's stored API key
            if endpoint_api_key:
                from src.endpoint_resolver import build_headers
                session.headers = build_headers(endpoint_api_key, endpoint_base_url)
            else:
                session.headers = {}
            # Persist to DB
            db = SessionLocal()
            try:
                db_session = db.query(DbSession).filter(DbSession.id == sid).first()
                if db_session:
                    db_session.model = model
                    db_session.endpoint_url = endpoint_url
                    db_session.headers = session.headers or {}
                    db_session.updated_at = utcnow_naive()
                    db.commit()
            finally:
                db.close()
            result["model"] = model
            result["endpoint_url"] = endpoint_url
        return result
    
    # ── `D-2026-10-09-01` §2 · this chat's approval mode ────────────────────
    #
    # One chat, two values, and the privilege an admin grants before the second
    # one is reachable. Here rather than in `prefs_routes.py` because the mode
    # lives on the `sessions` row beside `mode`, and this is the file that owns
    # that row (`Law 7`).
    #
    # **The adversary (`Law 17`) is the assistant itself.** A chat where the
    # model could switch its own gate off is the plainest self-escalation there
    # is (`P7-02`), and the model reaches HTTP through `app_api` on the
    # internal-tool loopback, which `app.py` attributes to the owner and
    # `require_admin` accepts outright. So the write asks
    # `request_is_a_person` (`B1005`) — which refuses the loopback and a bearer
    # token alike, whatever spelling of the path reached it — on top of
    # `_verify_session_owner` and the privilege.
    #
    # `app_api`'s blocklist is deliberately NOT extended, and the reason is its
    # shape rather than a judgement: `_APP_API_BLOCKLIST_METHOD_PATH` matches by
    # `startswith`, and this path carries the chat id in the middle, so the only
    # prefix that would catch it is `POST /api/session` — which would also
    # refuse chat creation and `inject_messages`, both of which the agent's own
    # `session_tools` use. `B896`'s own comment is the argument: *"a list of
    # doors is the wrong shape, because the next writer is not on it"*. The
    # refusal here is the control, and its 403 detail reaches the model as
    # `app_api`'s `body`, so it still reads a sentence rather than a bare code.

    @router.get("/session/{sid}/approval-mode")
    def get_approval_mode(request: Request, sid: str):
        """This chat's approval mode, and whether this person may change it.

        A read, so a token may have it: a paired client showing the chat should
        be able to say that the chat is on Auto. `may_set` is the privilege, so
        a client knows whether to offer the control at all — and it is advisory,
        because the write asks again (`P2-18`: a display-side gate does not
        work).

        `B1703`: and the warning a person accepts to turn it on — its words
        and its id, which the write must carry back — with the controls'
        labels, so the browser shows the server's words and holds no copy
        (`Law 7`, `Law 10`); and, while the chat is on Auto, who accepted it
        and when (`accepted`).

        `B1706`: and the composer's mode menu, in the same way — the setting's
        name (`setting_label`) and each mode's name, the word its chip shows
        and its one line (`modes`).
        """
        from src.approval_mode import (
            ApprovalMode, AUTO_LABEL, KEEP_ASKING_LABEL, PROCEED_LABEL, SETTING_LABEL,
            SUBJECT_CHAT, acceptance_for, chat_warning, may_use_auto, mode_choices, mode_for,
        )

        _verify_session_owner(request, sid)
        user = effective_user(request)
        mode = mode_for(
            sid, user,
            delegated_credential=is_delegated_credential(request),
            auth_manager=getattr(request.app.state, "auth_manager", None),
        )
        warning = chat_warning()
        record = acceptance_for(SUBJECT_CHAT, sid, user) if mode is ApprovalMode.AUTO else None
        return {
            "mode": mode.value,
            "auto": mode is ApprovalMode.AUTO,
            "label": AUTO_LABEL,
            "may_set": bool(
                request_is_a_person(request)
                and may_use_auto(
                    user,
                    auth_manager=getattr(request.app.state, "auth_manager", None),
                )
            ),
            "warning": warning["text"],
            "warning_id": warning["id"],
            "proceed_label": PROCEED_LABEL,
            "keep_asking_label": KEEP_ASKING_LABEL,
            "accepted": ({"by": record["by"], "at": record["at"], "warning_id": record["warning_id"]}
                         if record else None),
            "setting_label": SETTING_LABEL,
            "modes": mode_choices(),
        }

    @router.post("/session/{sid}/approval-mode")
    async def set_approval_mode(request: Request, sid: str):
        """Set this chat's approval mode to `manual` or `auto`.

        Four refusals, in this order, each with its own sentence:

          1. not this person's chat (`_verify_session_owner`);
          2. not a person at all — the agent's loopback or a bearer token
             (`B1005`, `B70`). Turning a gate off is a person's act;
          3. not a mode this product has;
          4. Auto, without `can_auto_approve`. Switching **to** `manual` is
             never refused by the privilege: a person who may not use Auto must
             still be able to turn it off, and an admin who revokes the
             privilege leaves chats that `mode_for` already reads as Manual;
          5. `B1703` / `D-2026-10-30-01`: Auto, without `accept_warning` naming
             the warning `GET` serves now — 400 with none, 409 for other words.
             With it, the acceptance is recorded (who, when, which warning,
             this chat) before the column moves, and answered as `accepted`.
             `manual` never asks for one: turning a gate back on never asks,
             and it withdraws the acceptance (`set_mode_for`).
        """
        from src.approval_mode import (
            ApprovalMode, AUTO_NOT_ALLOWED_SENTENCE, AutoRefused, coerce_approval_mode,
            may_use_auto, set_mode_for, turn_auto_on,
        )

        await asyncio.to_thread(_verify_session_owner, request, sid)
        if not request_is_a_person(request):
            raise HTTPException(
                403,
                "Only you can change this chat's approval mode.",
            )
        try:
            body = await request.json()
        except Exception:
            body = {}
        raw = (body or {}).get("mode")
        wanted = str(raw or "").strip().casefold()
        # Asked of the enum rather than coerced, because `coerce_approval_mode`
        # fails closed to `manual` and a typo silently turning Auto off would
        # read as the control not working (`Law 10`).
        if wanted not in {m.value for m in ApprovalMode}:
            raise HTTPException(400, "Approval mode is either 'manual' or 'auto'.")
        mode = coerce_approval_mode(wanted)
        user = effective_user(request)
        if mode is ApprovalMode.AUTO and not may_use_auto(
            user, auth_manager=getattr(request.app.state, "auth_manager", None),
        ):
            raise HTTPException(403, AUTO_NOT_ALLOWED_SENTENCE)
        if mode is ApprovalMode.AUTO:
            try:
                record = await asyncio.to_thread(
                    turn_auto_on, sid, user, (body or {}).get("accept_warning"))
            except AutoRefused as refused:
                raise HTTPException(refused.status, refused.sentence) from None
            logger.info("[approval] %s set chat %s to auto", user, sid)
            return {"mode": mode.value, "auto": True,
                    "accepted": {"by": record["by"], "at": record["at"],
                                 "warning_id": record["warning_id"]}}
        if not await asyncio.to_thread(set_mode_for, sid, mode):
            raise HTTPException(500, "That did not save. Try again.")
        logger.info(
            "[approval] %s set chat %s to %s", user, sid, mode.value,
        )
        return {"mode": mode.value, "auto": False}

    @router.post("/session/{sid}/inject_messages")
    async def inject_messages(request: Request, sid: str):
        """Bulk-inject messages into a session's history (for group chat sync)."""
        await asyncio.to_thread(_verify_session_owner, request, sid)
        try:
            sess = session_manager.get_session(sid)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)
        body = await request.json()
        messages = body.get("messages", [])
        from core.models import ChatMessage
        owner = effective_user(request)
        try:
            for message in messages:
                missing_id = reserve_message_upload_references(
                    upload_handler,
                    owner,
                    message.get("content"),
                    message.get("metadata"),
                )
                if missing_id:
                    raise HTTPException(
                        409,
                        f"Referenced upload is no longer available: {missing_id}",
                    )
        except (AttributeError, TypeError, ValueError) as exc:
            raise HTTPException(400, "Invalid message attachment metadata") from exc
        for m in messages:
            # B70. This blob is the caller's. Stripping the server-owned keys
            # keeps an approval card out of a transcript that is later read as
            # authority; the signature check in `core/models` is what actually
            # closes the path, and this means nothing has to be trusted twice.
            sess.add_message(ChatMessage(
                m["role"],
                m["content"],
                metadata=sanitize_client_message_metadata(m.get("metadata")),
            ))
        session_manager.save_sessions()
        return {"ok": True, "count": len(messages)}

    # (`B1453`: `POST /session/{sid}/delete`, "for navigator.sendBeacon on page
    # close", was here; nothing beacons it — unload deletes use `DELETE
    # /session/{sid}` with `keepalive` and `/sessions/bulk-delete`.)

    @router.post("/sessions/bulk-delete")
    async def bulk_delete_sessions(request: Request):
        """Delete multiple sessions: compare cleanup (via sendBeacon) and the
        sidebar's *Delete all unsorted* (`B1225`, every one of them, in one
        request). Each id is checked as the caller's; a starred chat is kept,
        as the one-chat delete keeps it; ``deleted`` is how many went."""
        from core.database import ChatMessage as _CM
        try:
            body = await request.json()
            ids = body.get("ids", [])
        except Exception:
            ids = []

        def _db_work():
            deleted_count = 0
            for sid in ids:
                try:
                    _verify_session_owner(request, sid, session_manager)
                
                    # Enforce "starred" protection consistent with single-session delete
                    db = SessionLocal()
                    try:
                        db_sess = db.query(DbSession).filter(DbSession.id == sid).first()
                        if db_sess and db_sess.is_important:
                            continue
                    finally:
                        db.close()

                    if session_manager.delete_session(sid):
                        deleted_count += 1
                except Exception:
                    pass
            return deleted_count
        # `B1223`: each chat is checked and deleted off the event loop, as the one-chat delete is.
        deleted_count = await asyncio.to_thread(_db_work)
        return {"deleted": deleted_count}

    @router.delete("/session/{sid}")
    def delete_session(request: Request, sid: str, only_if_empty: bool = False):
        """Permanently delete a session and all its messages.

        `P23-08` (DOCS-M-1): ``only_if_empty`` is how the document editor lets
        go of a chat it made only to hold a draft (a Reply's "Email: <subject>",
        a document started on the welcome screen) when the draft closes. The
        browser's message count can be stale — a message sent a moment ago — so
        the count is read here, from the stored rows and the live transcript,
        and a chat with any message is kept (409). Its documents are not
        deleted with it: ``delete_session`` detaches them into the Library.
        """
        _verify_session_owner(request, sid, session_manager)
        try:
            # Block deletion of starred/favorited sessions
            db = SessionLocal()
            try:
                db_sess = db.query(DbSession).filter(DbSession.id == sid).first()
                if db_sess and db_sess.is_important:
                    raise HTTPException(
                        status_code=403,
                        detail={"error": "SESSION_STARRED", "message": "Unstar the chat before deleting it."}
                    )
                if only_if_empty:
                    from core.database import ChatMessage as _StoredMessage
                    from core.label_stores import chat_rows   # `B2427`
                    with chat_rows(db, sid) as rows_db:
                        stored = rows_db.query(_StoredMessage.id).filter(
                            _StoredMessage.session_id == sid).first() is not None
                    live = getattr(session_manager, "sessions", {}).get(sid)
                    if stored or (live is not None and getattr(live, "history", None)):
                        raise HTTPException(409, "This chat has messages, so it stays.")
            finally:
                db.close()

            # Delete the session and all its messages
            if session_manager.delete_session(sid):
                return {"status": "deleted"}
            else:
                raise HTTPException(404, CHAT_GONE)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error deleting session {sid}: {e}")
            raise HTTPException(
                status_code=500,
                detail={
                    "error": "SESSION_DELETE_ERROR",
                    "message": "Failed to delete session"
                }
            )
    
    # (`B1453`: `DELETE /sessions/all` was here, an admin-only second door to
    # what Settings → Danger Zone → *Delete all chats* does. Its thorough half
    # — the chats' images too — is `wipe_every_session`, which that one door
    # now runs.)

    @router.post("/session/{sid}/archive")
    def archive_session(request: Request, sid: str):
        """Archive a session, keeping its data but removing it from active sessions."""
        _verify_session_owner(request, sid)
        try:
            # First check if session exists
            session_manager.get_session(sid)
            
            # Archive the session
            db = SessionLocal()
            try:
                db_session = db.query(DbSession).filter(DbSession.id == sid).first()
                if db_session:
                    db_session.archived = True
                    db_session.updated_at = utcnow_naive()
                    db.commit()
                    
                    # Update in memory if it exists
                    if sid in session_manager.sessions:
                        session_manager.sessions[sid].archived = True
                        
                    logger.info(f"Archived session {sid}")
                    return {"status": "archived"}
                else:
                    raise HTTPException(404, CHAT_GONE)
                    
            except HTTPException:
                raise
            except Exception as e:
                db.rollback()
                logger.error(f"Error archiving session {sid}: {e}")
                raise HTTPException(500, "Failed to archive session")
            finally:
                db.close()

        except KeyError:
            raise HTTPException(404, CHAT_GONE)
    
    @router.post("/session/{sid}/unarchive")
    def unarchive_session(request: Request, sid: str):
        """Restore an archived session back to the active session list."""
        _verify_session_owner(request, sid)
        db = SessionLocal()
        try:
            db_session = db.query(DbSession).filter(DbSession.id == sid).first()
            if not db_session:
                raise HTTPException(404, CHAT_GONE)
            db_session.archived = False
            db_session.updated_at = utcnow_naive()
            db.commit()
            # Reload into session manager so it appears in the active list
            try:
                if sid in session_manager.sessions:
                    session_manager.sessions[sid].archived = False
                else:
                    session_manager._load_session_from_db(sid)
            except Exception:
                pass  # Non-fatal — session will load on next access
            return {"status": "unarchived"}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Error unarchiving session {sid}: {e}")
            raise HTTPException(500, "Failed to unarchive session")
        finally:
            db.close()

    @router.get("/sessions/archived")
    def list_archived_sessions(request: Request, search: str = "", offset: int = 0, limit: int = 20, sort: str = "recent", model: str = ""):
        """List archived sessions for the archive browser."""
        user = effective_user(request)
        db = SessionLocal()
        try:
            q = db.query(DbSession).filter(DbSession.archived == True)
            if not user:
                raise HTTPException(403, "Authentication required")
            q = q.filter(_owned(DbSession, user))
            if search:
                safe_search = search.replace('%', r'\%').replace('_', r'\_')
                q = q.filter(DbSession.name.ilike(f"%{safe_search}%", escape='\\'))
            if model:
                # Contains match (mirrors the name filter above). The old
                # f"%{model}" was a SUFFIX-only match, so filtering by "gpt-4"
                # dropped "gpt-4o" and over-matched on shared suffixes; it also
                # left LIKE wildcards in the user value unescaped.
                safe_model = model.replace('%', r'\%').replace('_', r'\_')
                q = q.filter(DbSession.model.ilike(f"%{safe_model}%", escape='\\'))
            total = q.count()
            sort_map = {
                "recent": DbSession.updated_at.desc(),
                "oldest": DbSession.updated_at.asc(),
                "most-messages": DbSession.message_count.desc().nulls_last(),
                "alpha": DbSession.name.asc(),
            }
            order = sort_map.get(sort, DbSession.updated_at.desc())
            rows = q.order_by(order).offset(offset).limit(limit).all()
            sessions = []
            for s in rows:
                sessions.append({
                    "id": s.id,
                    "name": s.name,
                    "model": s.model,
                    "message_count": s.message_count or 0,
                    "created_at": s.created_at.isoformat() if s.created_at else None,
                    "updated_at": s.updated_at.isoformat() if s.updated_at else None,
                    "is_important": s.is_important,
                })
            return {"sessions": sessions, "total": total}
        finally:
            db.close()

    @router.get("/session/{sid}/export")
    def export_session(request: Request, sid: str, fmt: str = "md", filename: str = "",
                       run_id: str = ""):
        """Export the whole conversation as a downloadable file.

        Supported formats: md (markdown), txt (plain text), json, html.
        With fmt=diagnostics, return counts and stages for one eligible Agent or Apollo run only.

        `B1320` / `B1321`. The owner, 2026-10-09: *"I was trying to export
        the chat so you have it as a log with internal thoughts/reasoning from
        the LLM displayed... but it only exports 1 page (top portion of the
        chat) - never the FULL chat."* Two things were true at once. The chat's
        Export menu built its own transcript out of `#chat-history`, which
        holds one page (`sessions.js` asks `/api/history/{sid}` for 24
        messages on a desktop and 8 on a phone), so the export held that page;
        and this route, which reads the whole of `session.history`, carried the
        text of each message and **nothing else** — not the model's reasoning,
        not a tool call, not its output — which is the part the owner was
        trying to capture. The menu's items come here now, and every format
        carries what `_transcript_entries` reads.

        **Streamed, not paged.** `get_session` hydrates the whole history into
        memory as this session's one copy, so the export's cost was never the
        rows — it was joining them into a second full copy as one string and
        handing that to a third as the response body. The body is a generator
        over `_transcript_entries` instead: one message is formatted, yielded
        and let go, so a chat of any length exports whole at the cost of its
        longest message. Paging the response would have meant a second reader
        of the history with its own offsets, and an export the caller has to
        stitch back together is an export that can be cut (`Law 14`).
        """
        row = _verify_session_owner(request, sid)
        if fmt == "diagnostics":
            from src import nobody_mode
            from src.auth_helpers import request_is_a_person
            if (row is None or not request_is_a_person(request)
                    or nobody_mode.session_policy(row) != nobody_mode.OPEN):
                raise HTTPException(403, "Run diagnostics unavailable in this chat")
        # `B2427`. A label set that keeps its chats from leaving refuses here,
        # before a byte is read; one that allows export audits it.
        from src.chat_labels import export_refusal
        _db = SessionLocal()
        try:
            refused = export_refusal(_db, sid, effective_user(request))
            if not refused and fmt == "diagnostics":
                import json as _json
                from src.agent_timeline import export_turn
                report = export_turn(_db, sid, effective_user(request), run_id) if re.fullmatch(
                    r"[a-f0-9]{32}", run_id) else None
                if not report:
                    raise HTTPException(404, "No diagnostics available for that turn")
                return Response(
                    content=_json.dumps(report),
                    media_type="application/json",
                    headers={"Cache-Control": "no-store",
                             "X-Pantheon-Receipt-Id": run_id,
                             "Content-Disposition": f'attachment; filename="apollo-{run_id[:8]}.json"'})
        finally:
            _db.close()
        if refused:
            raise HTTPException(403, refused)
        try:
            session = session_manager.get_session(sid)
        except KeyError:
            raise HTTPException(404, CHAT_GONE)

        safe_name = re.sub(r'[^\w\-_]', '_', session.name)
        timestamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        filename = _sanitize_export_filename(filename)

        def _download(stream, media_type: str, ext: str):
            """One response shape for every format. `FORBIDDEN.md` Part 2: an
            export is a download — `Content-Disposition: attachment` stays, and
            the global `X-Content-Type-Options: nosniff` rides with it."""
            out_name = filename or f"conversation_{safe_name}_{timestamp}.{ext}"
            return StreamingResponse(
                stream,
                media_type=media_type,
                headers={"Content-Disposition": f"attachment; filename={out_name}"},
            )

        if fmt == "json":
            import json as _json

            def _json_stream():
                yield "{\n"
                yield '  "name": ' + _json.dumps(session.name, ensure_ascii=False) + ",\n"
                yield '  "model": ' + _json.dumps(session.model, ensure_ascii=False) + ",\n"
                yield '  "exported": ' + _json.dumps(datetime.now().isoformat()) + ",\n"
                yield '  "messages": [\n'
                first = True
                for entry in _transcript_entries(session):
                    # `Law 1`: `role` and `content` are the two keys this
                    # format has always carried; the rest are added beside them.
                    row = {
                        "role": entry["role"],
                        "content": entry["text"],
                    }
                    if entry["thinking"]:
                        row["thinking"] = "\n\n".join(entry["thinking"])
                        row["round_thinking"] = entry["thinking"]
                    if entry["tools"]:
                        row["tools"] = entry["tools"]
                    if entry["model"]:
                        row["model"] = entry["model"]
                    if entry["timestamp"]:
                        row["timestamp"] = entry["timestamp"]
                    if entry["stopped"]:
                        row["stopped"] = True
                    yield ("" if first else ",\n") + "    " + _json.dumps(row, ensure_ascii=False)
                    first = False
                yield "\n  ]\n}\n"

            return _download(_json_stream(), "application/json", "json")

        if fmt == "txt":
            def _txt_stream():
                for entry in _transcript_entries(session):
                    yield f"[{(entry['role'] or '').upper()}]\n"
                    for row in entry["tools"]:
                        step = f" step {row['round']}" if row["round"] is not None else ""
                        yield f"[TOOL {row['tool']}{step} — {row['status']}]\n"
                        if row["command"]:
                            yield f"  $ {row['command']}\n"
                        for line in (row["output"] or "").splitlines():
                            yield f"  {line}\n"
                        for line in (row["stderr"] or "").splitlines():
                            yield f"  stderr: {line}\n"
                    for i, part in enumerate(entry["thinking"], start=1):
                        label = f" step {i}" if len(entry["thinking"]) > 1 else ""
                        yield f"[THINKING{label}]\n{part}\n"
                    if entry["text"]:
                        yield f"{entry['text']}\n"
                    yield "\n"

            return _download(_txt_stream(), "text/plain", "txt")

        if fmt == "html":
            def _html_stream():
                safe_title = html.escape(session.name or "")
                yield (
                    "<!DOCTYPE html><html><head>"
                    f"<meta charset='utf-8'><title>{safe_title}</title>"
                    "<style>body{font-family:monospace;max-width:800px;margin:2rem auto;padding:0 1rem;background:#111;color:#ddd}"
                    ".msg{margin:1rem 0;padding:0.8rem;border-radius:6px;border:1px solid #333}"
                    ".user{background:#1a1a2e}.ai{background:#1a2e1a}"
                    ".role{font-weight:bold;margin-bottom:0.4rem;opacity:0.7;text-transform:uppercase;font-size:0.85em}"
                    "pre{background:#000;padding:0.5rem;border-radius:4px;overflow-x:auto;white-space:pre-wrap;word-break:break-word}"
                    # `B1321`: the reasoning and the tool calls, in the
                    # export because they are what the owner was capturing.
                    ".think,.tool{margin:0.5rem 0;border:1px solid #333;border-radius:4px;padding:0.4rem 0.6rem}"
                    ".think{background:#15151f}.tool{background:#1f1a15}"
                    ".think>summary,.tool>summary{cursor:pointer;opacity:0.75;font-size:0.85em}"
                    ".tool-head{font-size:0.85em;opacity:0.8}"
                    # `B1322`: this file is what the chat's PDF item prints,
                    # so it has to read on paper: ink-light, and no message
                    # split across a page break.
                    "@media print{body{background:#fff;color:#000;max-width:none;margin:0;font-size:11pt}"
                    ".msg{break-inside:avoid;border-color:#bbb}.user{background:#f2f2f7}.ai{background:#f1f7f1}"
                    ".think{background:#f7f7fb}.tool{background:#fbf8f2}pre{background:#f4f4f4;color:#000}"
                    ".think,.tool{border-color:#ccc}details{display:block}}"
                    "</style></head><body>"
                    f"<h1>{safe_title}</h1>"
                )
                for entry in _transcript_entries(session):
                    role = entry["role"]
                    cls = "user" if role == "user" else "ai"
                    head = html.escape(role or "")
                    if entry["model"] and role != "user":
                        head += " · " + html.escape(entry["model"])
                    if entry["timestamp"]:
                        head += " · " + html.escape(entry["timestamp"])
                    yield f'<div class="msg {cls}"><div class="role">{head}</div>'
                    for row in entry["tools"]:
                        step = f" · step {row['round']}" if row["round"] is not None else ""
                        yield (
                            '<details class="tool" open><summary>'
                            + html.escape(f"{row['tool']}{step} — {row['status']}")
                            + "</summary>"
                        )
                        if row["command"]:
                            yield f'<div class="tool-head"><pre>{html.escape(row["command"])}</pre></div>'
                        if row["output"]:
                            yield f"<pre>{html.escape(row['output'])}</pre>"
                        if row["stderr"]:
                            yield f"<pre>{html.escape(row['stderr'])}</pre>"
                        yield "</details>"
                    for i, part in enumerate(entry["thinking"], start=1):
                        label = f"Thinking · step {i}" if len(entry["thinking"]) > 1 else "Thinking"
                        yield (
                            f'<details class="think" open><summary>{html.escape(label)}</summary>'
                            f"<pre>{html.escape(part)}</pre></details>"
                        )
                    if entry["text"]:
                        body = html.escape(entry["text"]).replace("\n", "<br>")
                        yield f"<div>{body}</div>"
                    if entry["stopped"]:
                        yield '<div class="role">stopped</div>'
                    yield "</div>"
                yield "</body></html>"

            return _download(_html_stream(), "text/html", "html")

        # Default: markdown
        def _md_stream():
            yield f"# Conversation: {session.name}\n"
            yield f"*Exported on: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}*\n"
            yield f"*Model: {session.model}*\n"
            yield "\n---\n\n"
            for entry in _transcript_entries(session):
                yield f"### {(entry['role'] or '').upper()}\n"
                for row in entry["tools"]:
                    step = f" · step {row['round']}" if row["round"] is not None else ""
                    yield f"**Tool: {row['tool']}**{step} — {row['status']}\n\n"
                    if row["command"]:
                        yield f"```\n{row['command']}\n```\n\n"
                    if row["output"]:
                        yield f"```\n{row['output']}\n```\n\n"
                    if row["stderr"]:
                        yield f"```\nstderr: {row['stderr']}\n```\n\n"
                for i, part in enumerate(entry["thinking"], start=1):
                    label = f"**Thinking · step {i}**" if len(entry["thinking"]) > 1 else "**Thinking**"
                    yield f"{label}\n\n"
                    yield "\n".join("> " + line for line in part.splitlines()) + "\n\n"
                if entry["text"]:
                    yield f"{entry['text']}\n\n"
                yield "---\n\n"

        return _download(_md_stream(), "text/markdown", "md")
    
    # (`B1453`: `POST /sessions/save` — flush sessions to disk — and `POST
    # /session/openai` — a dedicated OpenAI session from the server's
    # `OPENAI_API_KEY` — were here. Neither had a caller: sessions save as they
    # change, and an OpenAI chat is an endpoint like any other.)

    @router.post("/session/{session_id}/important")
    def mark_session_important(request: Request, session_id: str, important: bool = Form(True)):
        """Mark a session as important to protect it from automatic cleanup."""
        _verify_session_owner(request, session_id)
        try:
            # Validate session exists
            session_manager.get_session(session_id)

            # Update in database
            db = SessionLocal()
            try:
                db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
                if db_session:
                    db_session.is_important = important
                    db_session.updated_at = utcnow_naive()
                    db.commit()

                    # Update in memory if it exists
                    if session_id in session_manager.sessions:
                        session_manager.sessions[session_id].is_important = important

                    return {"status": "success", "is_important": important}
                else:
                    raise HTTPException(404, CHAT_GONE)

            except HTTPException:
                raise
            except Exception as e:
                db.rollback()
                logger.error(f"Error updating session {session_id} importance: {e}")
                raise HTTPException(500, "Failed to update session importance")
            finally:
                db.close()

        except KeyError:
            raise HTTPException(404, CHAT_GONE)

    # `B1529`: `POST /api/session/{id}/compact` is answered by
    # `routes/history/history_routes.compact_session` alone. The handler here
    # was registered first and shadowed that one, so the live compact stored
    # only a `system` summary and left no *Chat compacted* line; what it did
    # better (the adaptive tail, a refusal for a short chat) moved there.

    @router.post("/sessions/auto-sort")
    def auto_sort_sessions(request: Request, skip_llm: bool = False):
        """Use AI to categorize all sessions into folders.

        Phase 1 deletes empty/throwaway sessions and Phase 2 asks the LLM
        to assign folders. When `skip_llm=true` the endpoint returns
        after Phase 1 — used by the "Tidy (no AI)" UI affordance so
        users can clean junk without spending tokens.
        """
        from src.llm_core import llm_call
        user = effective_user(request)
        user_sessions = _every_listed_chat(session_manager, user)

        # Delete empty and throwaway sessions before sorting
        from core.database import ChatMessage as DbMsg
        db = SessionLocal()
        deleted_empty = 0
        deleted_throwaway = 0
        # Names that indicate a throwaway/test session (case-insensitive exact or prefix match)
        _THROWAWAY_NAMES = {
            "test", "testing", "asdf", "asd", "hello", "hi", "hey",
            "yo", "sup", "hola", "hii", "hiii", "heyo",
            "foo", "bar", "baz", "tmp", "temp", "scratch", "untitled",
            "delete", "remove", "junk", "trash", "xxx",
            "abc", "qwerty", "blah", "stuff", "whatever", "idk",
            "ok", "lol", "bruh", "hmm", "hm", "meh",
        }
        _THROWAWAY_MAX_MESSAGES = 4  # only delete if <= this many messages
        try:
            # Only the caller's own chats. An auth-off install once sorted
            # everyone's here when nobody was signed in (`D-2026-10-07-02` §2).
            rows_q = db.query(DbSession).filter(DbSession.archived == False)
            rows_q = rows_q.filter(_owned(DbSession, user))
            rows = rows_q.limit(2000).all()
            folder_map = {r.id: r.folder for r in rows}
            # Precompute per-session message counts in TWO aggregate queries
            # instead of 1–3 queries PER session — with many chats the per-row
            # loop was doing thousands of round-trips and blowing the timeout.
            from sqlalchemy import func as _sa_func
            _counts = dict(db.query(DbMsg.session_id, _sa_func.count(DbMsg.id)).group_by(DbMsg.session_id).all())
            _asst_counts = dict(
                db.query(DbMsg.session_id, _sa_func.count(DbMsg.id))
                .filter(DbMsg.role == "assistant").group_by(DbMsg.session_id).all()
            )
            cleanup_now = utcnow_naive()
            for row in rows:
                # Never delete important sessions
                if getattr(row, 'is_important', False):
                    continue
                # Always delete incognito sessions during cleanup. `B2097`: by
                # either name (the browser's is *Nobody*), whole, and not one
                # still in use (`src/session_actions.run_auto_sort`, the same).
                if is_nobody_session_name(row.name):
                    if is_session_recently_active(row, now=cleanup_now):
                        continue
                    should_delete = True
                    deleted_throwaway += 1
                    db.delete(row)
                    if hasattr(session_manager, 'delete_session'):
                        session_manager.delete_session(row.id)
                    continue
                if is_session_recently_active(row, now=cleanup_now):
                    continue
                # `B2427`. An air-gapped chat's messages are in its compartment,
                # out of these counts' reach: never taken for empty or trivial
                # here. Its labels' retention purge is what ends it.
                if getattr(row, "compartment", None):
                    continue
                msg_count = _counts.get(row.id, 0)
                should_delete = False
                if msg_count == 0:
                    should_delete = True
                    deleted_empty += 1
                # `B1781`: a chat the model answered is never a throwaway. Its
                # title is no evidence either way: "New chat" is the title of
                # every chat not yet named (`P23-04`), "Chat: …" another, and a
                # 1-3 word prompt like "Explain quicksort" has a real answer.
                elif msg_count <= _THROWAWAY_MAX_MESSAGES and _asst_counts.get(row.id, 0) == 0:
                    name = (row.name or "").strip().lower()
                    # Check first user message content (AI renames sessions, so
                    # "hi" becomes "Casual Greeting Exchange" — name alone won't match)
                    first_msg = db.query(DbMsg.content).filter(
                        DbMsg.session_id == row.id, DbMsg.role == "user"
                    ).order_by(DbMsg.timestamp).first()
                    first_text = (first_msg[0] or "").strip().lower() if first_msg else ""
                    # Count assistant messages — if user sent something but AI never replied, it's dead
                    assistant_count = _asst_counts.get(row.id, 0)
                    if name in _THROWAWAY_NAMES or first_text in _THROWAWAY_NAMES:
                        should_delete = True
                        deleted_throwaway += 1
                    # Single user message with no AI response = dead session
                    elif msg_count == 1 and assistant_count == 0:
                        should_delete = True
                        deleted_throwaway += 1
                    # Short phrase (1-3 words) with no real AI conversation (<=2 msgs)
                    elif msg_count <= 2 and first_text and len(first_text.split()) <= 3 and len(first_text) <= 40:
                        should_delete = True
                        deleted_throwaway += 1
                if should_delete:
                    db.delete(row)
                    if hasattr(session_manager, 'delete_session'):
                        session_manager.delete_session(row.id)
            if deleted_empty or deleted_throwaway:
                db.commit()
                logger.info(f"Auto-sort: deleted {deleted_empty} empty + {deleted_throwaway} throwaway sessions")
        finally:
            db.close()

        # Re-fetch after cleanup
        if deleted_empty or deleted_throwaway:
            user_sessions = _every_listed_chat(session_manager, user)

        # Short-circuit when the caller only wanted the cleanup phase
        # (the "Tidy (no AI)" path). Shape mirrors the post-Phase-1
        # branch below so the frontend can render the same toast.
        if skip_llm:
            return {
                "status": "ok",
                "updated": 0,
                "folders": [],
                "deleted_empty": deleted_empty,
                "deleted_throwaway": deleted_throwaway,
                "unfiled_remaining": 0,
                "skipped_llm": True,
            }

        # Tidy works in batches: only sessions that don't already have a
        # folder, capped at TIDY_BATCH_SIZE (most recent first). Sending
        # all 100+ chats to one LLM call blows the context window, makes
        # the request slow, and re-bills the same tokens every click for
        # already-sorted chats. Skipping sessions with `current_folder`
        # means each Tidy press only handles new unfiled chats.
        TIDY_BATCH_SIZE = 15
        all_candidates = []
        for s in user_sessions:
            if s.archived or is_nobody_session_name(s.name):   # `B2097`
                continue
            if folder_map.get(s.id):
                # Already in a folder — skip on this pass.
                continue
            name = s.name or "(unnamed)"
            all_candidates.append({
                "id": s.id,
                "name": name,
                "updated_at": getattr(s, "updated_at", None) or getattr(s, "created_at", None) or "",
                "current_folder": None,
            })

        # Most-recent first, then take the top N for this batch.
        all_candidates.sort(key=lambda x: x.get("updated_at") or "", reverse=True)
        unfiled_total = len(all_candidates)
        session_list = all_candidates[:TIDY_BATCH_SIZE]

        if len(session_list) < 2:
            if deleted_empty or deleted_throwaway:
                return {
                    "status": "ok",
                    "updated": 0,
                    "folders": [],
                    "deleted_empty": deleted_empty,
                    "deleted_throwaway": deleted_throwaway,
                    "unfiled_remaining": unfiled_total,
                }
            return {"status": "skipped", "reason": "No unfiled chats to sort"}

        # Pick an endpoint — prefer admin-configured task endpoint
        from src.task_endpoint import resolve_task_endpoint
        url, model, headers = resolve_task_endpoint(owner=user)
        if not url:
            url, model, headers = _pick_endpoint_for_sort(owner=user)
        if not url:
            raise HTTPException(503, "No available model endpoint for auto-sort")

        # Build prompt
        names_text = "\n".join(f'  "{s["id"][:8]}": "{s["name"]}"' for s in session_list)
        prompt = (
            "You are a session organizer. Group these chat sessions into folders by topic.\n\n"
            "Rules:\n"
            "- Be aggressive about grouping — put EVERY session in a folder\n"
            "- Use short folder names (2-4 words max)\n"
            "- Use the 8-char ID prefixes exactly as given\n"
            "- Output ONLY raw JSON, no markdown fences, no explanation\n\n"
            "Required JSON format:\n"
            '{"folders": {"Folder Name": ["id_prefix1", "id_prefix2"], "Other Folder": ["id_prefix3"]}}\n\n'
            f"Sessions (id_prefix: name):\n{{\n{names_text}\n}}"
        )

        try:
            logger.info(f"Auto-sort: using model={model} at {url}")
            # 16384 (was 4096): with many chats the folder JSON is large, and a
            # reasoning model spends tokens thinking first — 4096 truncated the
            # JSON mid-output, so it never parsed ("invalid JSON for auto-sort").
            raw = llm_call(url, model, [{"role": "user", "content": prompt}],
                           temperature=0.3, max_tokens=16384, headers=headers, timeout=120)
            logger.info(f"Auto-sort raw response ({len(raw)} chars): {raw[:300]}")
            # Extract JSON from response — handle markdown fences, leading text,
            # reasoning-model <think> blocks, and trailing commas.
            text = raw.strip()
            # Reasoning models emit <think>…</think> (often containing { } that
            # would derail the brace scan) before the answer — drop it first,
            # in one forward pass (`B1916`).
            text = strip_closed_think_blocks(text).strip()

            def _loads_lenient(s):
                """Parse JSON, retrying once with trailing commas stripped."""
                if not s:
                    return None
                for cand in (s, re.sub(r',(\s*[}\]])', r'\1', s)):
                    try:
                        return json.loads(cand)
                    except json.JSONDecodeError:
                        continue
                return None

            result = _loads_lenient(text)
            # Markdown code fence. Possessive `\s*+` (`B1917`): an opening fence
            # and a run of spaces with no closing fence was read once per space.
            if result is None:
                fence_match = re.search(r'```(?:json)?\s*+\n?([\s\S]*?)```', text)
                if fence_match:
                    result = _loads_lenient(fence_match.group(1).strip())
            # First { … last } block
            if result is None:
                brace_start = text.find('{')
                brace_end = text.rfind('}')
                if brace_start >= 0 and brace_end > brace_start:
                    result = _loads_lenient(text[brace_start:brace_end + 1])
            if result is None:
                logger.error(f"Auto-sort: could not parse JSON from: {text[:500]}")
                raise HTTPException(502, "The model's answer could not be read. Try another utility model (Settings → AI Defaults).")
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Auto-sort LLM call failed: {e}")
            raise HTTPException(502, f"Auto-sort failed: {str(e)}")

        folders = result.get("folders", {})
        if not folders:
            return {"status": "skipped", "reason": "AI found no groupings"}

        # Build id -> folder map
        id_prefix_map = {s["id"][:8]: s["id"] for s in session_list}
        assignments = {}
        for folder_name, ids in folders.items():
            for sid_or_prefix in ids:
                # Match by full ID or prefix
                full_id = None
                if sid_or_prefix in id_prefix_map.values():
                    full_id = sid_or_prefix
                else:
                    # Try prefix match
                    prefix = sid_or_prefix.rstrip(".").rstrip(" ")
                    if prefix in id_prefix_map:
                        full_id = id_prefix_map[prefix]
                    else:
                        # Fuzzy prefix match
                        for p, fid in id_prefix_map.items():
                            if fid.startswith(prefix) or prefix.startswith(p):
                                full_id = fid
                                break
                if full_id:
                    assignments[full_id] = folder_name

        # Apply folder assignments
        updated = 0
        db = SessionLocal()
        try:
            for sid, folder_name in assignments.items():
                db_session_q = db.query(DbSession).filter(DbSession.id == sid)
                db_session_q = db_session_q.filter(_owned(DbSession, user))
                db_session = db_session_q.first()
                if db_session:
                    db_session.folder = folder_name
                    db_session.updated_at = utcnow_naive()
                    updated += 1
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Auto-sort DB update failed: {e}")
            raise HTTPException(500, "Failed to apply folder assignments")
        finally:
            db.close()

        # How many unfiled chats are left after this batch — the
        # frontend uses this to decide whether to show "Tidy more" or
        # "All sorted!" in the toast.
        unfiled_remaining_after = max(0, unfiled_total - updated)
        return {
            "status": "ok",
            "folders": list(folders.keys()),
            "updated": updated,
            "deleted_empty": deleted_empty,
            "deleted_throwaway": deleted_throwaway,
            "unfiled_remaining": unfiled_remaining_after,
            # `P9-09`. Which model chose the folders — provenance on what a
            # model produced. Only on this answer: the cleanup-only answers
            # above asked no model, and naming one there would be a guess.
            "model": model,
        }

    @router.get("/session/{session_id}/context_info")
    async def get_context_info(request: Request, session_id: str):
        """Get the real context length for a session's model from the endpoint."""
        await asyncio.to_thread(_verify_session_owner, request, session_id)
        session = session_manager.get_session(session_id)
        if not session:
            raise HTTPException(404, CHAT_GONE)
        if not session.endpoint_url or not session.model:
            return {"context_length": None}
        try:
            from src.model_context import get_context_length
            # `B1588`: the window is read from the endpoint table, or asked of
            # the server — on a worker thread, not the event loop.
            ctx = await asyncio.to_thread(get_context_length, session.endpoint_url, session.model)
            return {"context_length": ctx, "model": session.model}
        except Exception:
            return {"context_length": None}

    return router
