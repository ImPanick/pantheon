# SPDX-License-Identifier: AGPL-3.0-or-later
# core/session_manager.py
"""
Session management — all session business logic and DB operations.

This is the single place that handles:
- Loading/saving sessions to database
- Adding messages to sessions
- Session lifecycle (create, archive, delete)
"""

from src.owner_ids import owned as _owned  # `B2551`: account id first
import json
import uuid
import logging
from datetime import datetime, timezone, timedelta
from typing import Dict, Optional

from sqlalchemy import func

from .label_stores import session_db as _session_db, forget_chat as _forget_compartment_chat
from .database import Session as DbSession, ChatMessage as DbChatMessage, Document as DbDocument, SessionLocal, utcnow_naive
from .models import Session, ChatMessage
from src.attachment_refs import persistable_message_content
from src.upload_handler import reserve_message_upload_references

# Re-export singleton accessors from models for convenience
from .models import set_session_manager_instance, get_session_manager_instance

logger = logging.getLogger(__name__)
_UNSCOPED = object()


def _message_timestamp_iso(value: Optional[datetime]) -> Optional[str]:
    """Return a stable ISO timestamp for chat message metadata."""
    if not value:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.isoformat().replace("+00:00", "Z")


def _author_of(message) -> Optional[str]:
    """`B2562`. The account that sent *message* in a chat with participants
    (``metadata.author_id``), for its row; None for the owner's own."""
    author = (getattr(message, "metadata", None) or {}).get("author_id")
    return str(author)[:36] if author else None


def _parse_msg_content(raw):
    """Parse message content from DB — deserialises JSON arrays back to lists
    (multimodal content with image/audio attachments)."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.startswith('[{') and '"type"' in raw:
        try:
            parsed = json.loads(raw)
            # Only treat as serialized multimodal content when EVERY element is
            # a dict whose "type" is a recognized content-block kind. Otherwise a
            # plain text message that merely *looks* like a JSON array of objects
            # (e.g. a user pasting an API schema/sample with a "type" field) was
            # silently parsed back into a list, destroying the original string.
            _BLOCK_TYPES = {
                "text", "image", "image_url", "audio", "input_audio",
                "input_image", "document", "file",
            }
            if (isinstance(parsed, list) and parsed
                    and all(isinstance(p, dict) and p.get("type") in _BLOCK_TYPES
                            for p in parsed)):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return raw


def _index_for_meaning(message_ids) -> None:
    """`P9-15c`. Hand saved messages to the search-by-meaning index, which
    embeds them on its own thread once the app has started it. Never raises:
    a message that is saved and not indexed is found by keyword, and the
    index's backfill finds it later."""
    try:
        from src.chat_vector import chat_index
        index = chat_index()
        for mid in message_ids:
            if mid:
                index.index_soon(mid)
    except Exception:  # noqa: BLE001 — never a reason a message is not saved
        pass


class SessionManager:
    """
    Manages chat sessions with database persistence.

    Usage:
        manager = SessionManager()
        session = manager.create_session(id, name, url, model)
        manager.add_message(session.id, ChatMessage("user", "hello"))
        session = manager.get_session(session_id)
    """

    def __init__(self):
        # `B2157`: a `sessions_file` argument was taken here and ignored since
        # sessions moved into the database. (`SESSIONS_FILE` names the sign-in
        # token file `core/auth.py` keeps, which made passing it misleading.)
        self.sessions: Dict[str, Session] = {}
        self.upload_handler = None
        self.load_sessions()

    # ------------------------------------------------------------------
    # Loading
    # ------------------------------------------------------------------

    def load_sessions(self):
        """Load recent session METADATA from the database — messages are
        hydrated on demand by `get_session`. Previously this walked every
        message of every session into RAM at boot, which on a long-running
        personal-server box could be tens of thousands of rows held forever
        in `self.sessions`.
        """
        db = SessionLocal()
        try:
            db_sessions = db.query(DbSession).filter(
                DbSession.archived == False,
                DbSession.messages.any(),
            ).order_by(DbSession.last_accessed.desc()).limit(100).all()

            # message_count is derived metadata and can drift after interrupted
            # or legacy writes. Count only the bounded discovery set so startup
            # remains metadata-only while lazy hydration sees an authoritative
            # positive count for every discovered non-empty session.
            message_counts = {}
            if db_sessions:
                message_counts = dict(
                    db.query(DbChatMessage.session_id, func.count(DbChatMessage.id))
                    .filter(DbChatMessage.session_id.in_([row.id for row in db_sessions]))
                    .group_by(DbChatMessage.session_id)
                    .all()
                )

            loaded_count = 0
            for db_session in db_sessions:
                try:
                    session = self._db_to_session_meta(db_session)
                    if session is not None:
                        session.message_count = message_counts[db_session.id]
                        self.sessions[db_session.id] = session
                        loaded_count += 1
                except Exception as e:
                    logger.error(f"Error loading session {db_session.id}: {e}")
                    continue

            logger.info(f"Loaded {loaded_count} session(s) (metadata only)")

        except Exception as e:
            logger.error(f"Error loading sessions: {e}")
            self.sessions = {}
        finally:
            db.close()

    def _db_to_session_meta(self, db_session: DbSession) -> Optional[Session]:
        """Build a Session with empty history. `get_session` will hydrate
        messages from the DB on first read."""
        headers = db_session.headers
        if isinstance(headers, str):
            try:
                headers = json.loads(headers)
            except json.JSONDecodeError:
                headers = {}
        session = Session(
            id=db_session.id,
            name=db_session.name,
            endpoint_url=db_session.endpoint_url,
            model=db_session.model,
            rag=db_session.rag,
            archived=db_session.archived,
            headers=headers,
            history=[],
            owner=getattr(db_session, "owner", None),
            is_important=getattr(db_session, "is_important", False) or False,
            label_set=getattr(db_session, "label_set", None) or "",
        )
        session.message_count = getattr(db_session, "message_count", 0) or 0
        return session

    def _db_to_session(self, db_session: DbSession, db) -> Optional[Session]:
        """Convert a database session to a Session object."""
        history = []

        # Try relationship first, then direct query
        if db_session.messages:
            for db_msg in db_session.messages:
                meta = json.loads(db_msg.meta_data) if db_msg.meta_data else {}
                if meta is None: meta = {}
                meta['_db_id'] = db_msg.id
                meta.setdefault('timestamp', _message_timestamp_iso(db_msg.timestamp))
                history.append(ChatMessage(
                    role=db_msg.role,
                    content=_parse_msg_content(db_msg.content),
                    metadata=meta,
                ))
        else:
            db_messages = db.query(DbChatMessage).filter(
                DbChatMessage.session_id == db_session.id
            ).order_by(DbChatMessage.timestamp).all()

            for db_msg in db_messages:
                meta = json.loads(db_msg.meta_data) if db_msg.meta_data else {}
                if meta is None: meta = {}
                meta['_db_id'] = db_msg.id
                meta.setdefault('timestamp', _message_timestamp_iso(db_msg.timestamp))
                history.append(ChatMessage(
                    role=db_msg.role,
                    content=_parse_msg_content(db_msg.content),
                    metadata=meta,
                ))

        if not history:
            return None

        # Parse headers
        headers = db_session.headers
        if isinstance(headers, str):
            try:
                headers = json.loads(headers)
            except json.JSONDecodeError:
                headers = {}

        session = Session(
            id=db_session.id,
            name=db_session.name,
            endpoint_url=db_session.endpoint_url,
            model=db_session.model,
            rag=db_session.rag,
            archived=db_session.archived,
            headers=headers,
            history=history,
            owner=getattr(db_session, 'owner', None),
            is_important=getattr(db_session, 'is_important', False) or False,
            label_set=getattr(db_session, 'label_set', None) or "",
        )

        # The rows just loaded are the whole transcript, so they — not the
        # denormalized sessions.message_count column — are the truth for this
        # cached object. get_session's hydration gate compares against this
        # number; seeding it from a drifted column would ask for a reload that
        # can never close the gap.
        session.message_count = len(history)
        return session

    # ------------------------------------------------------------------
    # Message operations
    # ------------------------------------------------------------------

    def add_message(self, session_id: str, message: ChatMessage):
        """
        Add a message to a session and persist to database.

        Updates the authoritative history list and persists through this
        manager directly so tests and temporary managers do not depend on the
        process-wide session-manager singleton.

        Args:
            session_id: Session ID
            message: ChatMessage to add
        """
        session = self.get_session(session_id)
        session.history.append(message)
        session._history = session.history
        session.message_count = len(session.history)

        self._persist_message(session_id, message)

    def _persist_message(self, session_id: str, message: ChatMessage):
        """Persist a single message to the database (`B2427`: the chat's
        compartment, when it is in one)."""
        db = _session_db(session_id, SessionLocal)
        try:
            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session is None:
                # A stream/tool callback can outlive a session delete. Do not
                # create a chat_messages row with no parent session; also drop
                # any stale cached session so later writes fail closed too.
                self.sessions.pop(session_id, None)
                logger.warning("Dropping message for deleted session %s", session_id)
                return

            missing_upload_id = reserve_message_upload_references(
                getattr(self, "upload_handler", None),
                getattr(db_session, "owner", None),
                message.content,
                message.metadata,
            )
            if missing_upload_id:
                raise ValueError(
                    f"Referenced upload is no longer available: {missing_upload_id}"
                )

            msg_id = str(uuid.uuid4())
            msg_time = utcnow_naive()
            if message.metadata is None:
                message.metadata = {}
            message.metadata.setdefault('timestamp', _message_timestamp_iso(msg_time))
            # Multimodal content may contain provider data URLs for the live
            # model call. Persist only readable text plus attachment references
            # so chat_messages/FTS do not duplicate upload bytes.
            _content = persistable_message_content(message.content, message.metadata)
            db_message = DbChatMessage(
                id=msg_id,
                session_id=session_id,
                role=message.role,
                content=_content,
                meta_data=json.dumps(message.metadata) if message.metadata else None,
                author_id=_author_of(message),
                timestamp=msg_time,
            )
            db.add(db_message)

            if session_id in self.sessions:
                db_session.message_count = len(self.sessions[session_id].history)
            else:
                db_session.message_count = 0
            _now = datetime.now(timezone.utc)
            db_session.last_accessed = _now
            # Clean "last conversation" timestamp — only bumped here on a
            # real message persist, so it powers an accurate "Last active"
            # sort that ignores renames / model swaps / mere opens.
            db_session.last_message_at = _now

            db.commit()

            # Store DB ID on the in-memory message for edit/delete by ID
            message.metadata['_db_id'] = msg_id

            logger.debug(f"Persisted message to session {session_id}")
            _index_for_meaning([msg_id])

        except Exception as e:
            logger.error(f"Error persisting message: {e}")
            db.rollback()
        finally:
            db.close()

    def truncate_messages(self, session_id: str, keep_count: int) -> bool:
        """Truncate session history, keeping only the first `keep_count` messages."""
        session = self.get_session(session_id)

        if keep_count < 0:
            return False

        db = _session_db(session_id, SessionLocal)
        try:
            db_messages = db.query(DbChatMessage).filter(
                DbChatMessage.session_id == session_id
            ).order_by(DbChatMessage.timestamp).all()

            deleted = 0
            for msg in db_messages[keep_count:]:
                db.delete(msg)
                deleted += 1

            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session:
                # keep_count can exceed the real message total (e.g. the AI tool
                # defaults to keep_count=10 on a short session); message_count must
                # track the rows that actually remain, not the requested cap.
                db_session.message_count = min(keep_count, len(db_messages))
                db_session.updated_at = datetime.now(timezone.utc)

            db.commit()

            # Update in-memory
            session.history = session.history[:keep_count]
            session._history = session.history

            logger.info(f"Truncated session {session_id} to {keep_count} messages")
            return True

        except Exception as e:
            logger.error(f"Error truncating session: {e}")
            db.rollback()
            return False
        finally:
            db.close()

    def replace_messages(self, session_id: str, messages: list) -> bool:
        """Replace a session's persisted and in-memory history atomically."""
        session = self.get_session(session_id)
        db = _session_db(session_id, SessionLocal)
        try:
            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session is None:
                logger.warning("Cannot replace history for missing session %s", session_id)
                return False

            # Reserve every incoming attachment before removing any durable
            # message row. reserve_upload() shares the upload lifecycle lock
            # with cleanup, so an upload cannot be deleted between this
            # ownership check/access touch and the replacement transaction.
            # A failed reservation must leave the existing transcript intact.
            for message in messages:
                missing_upload_id = reserve_message_upload_references(
                    getattr(self, "upload_handler", None),
                    getattr(db_session, "owner", None),
                    message.content,
                    message.metadata,
                )
                if missing_upload_id:
                    raise ValueError(
                        f"Referenced upload is no longer available: {missing_upload_id}"
                    )

            db.query(DbChatMessage).filter(DbChatMessage.session_id == session_id).delete()
            now = datetime.now(timezone.utc)
            for i, message in enumerate(messages):
                msg_id = str(uuid.uuid4())
                db_message = DbChatMessage(
                    id=msg_id,
                    session_id=session_id,
                    role=message.role,
                    # Mirrors _persist_message: keep raw media bytes out of the
                    # persisted transcript and search index.
                    content=persistable_message_content(message.content, message.metadata),
                    meta_data=json.dumps(message.metadata) if message.metadata else None,
                    author_id=_author_of(message),
                    timestamp=now + timedelta(microseconds=i),
                )
                db.add(db_message)
                if message.metadata is None:
                    message.metadata = {}
                message.metadata["_db_id"] = msg_id

            db_session.message_count = len(messages)
            db_session.updated_at = now
            db_session.last_accessed = now
            db_session.last_message_at = now

            db.commit()
            _index_for_meaning([(m.metadata or {}).get("_db_id") for m in messages])
            session.history = list(messages)
            session._history = session.history
            session.message_count = len(messages)
            logger.info("Replaced session %s history with %d messages", session_id, len(messages))
            return True
        except Exception as e:
            logger.error("Error replacing session history: %s", e)
            db.rollback()
            return False
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Session CRUD
    # ------------------------------------------------------------------

    def get_session(self, session_id: str, *, row=None, owner=_UNSCOPED) -> Session:
        """Get a session by ID, loading complete DB history when needed.

        Sessions seeded by ``load_sessions`` start with empty history, and a
        cached session can also become partially stale. Refresh metadata first,
        then hydrate whenever the cached transcript is short of the stored rows.
        Model-send routes enter through this method before building context,
        while paginated display history reads SQLite directly.

        The gate compares against ``sync_session_metadata``'s reconciled count
        (the real ``chat_messages`` total), never the denormalized column, so a
        hydrate always closes the gap and the next read is a cache hit.

        ``row`` (`B1201`) is the chat's ``sessions`` row when the caller has
        just read it — ``_verify_session_owner`` returns it — and the refresh
        uses it instead of reading it again.

        With ``owner``, verify the persisted account before hydration or a
        last-accessed write. A refused tool call must not touch another chat.
        """
        if owner is not _UNSCOPED:
            from src.owner_ids import owns
            if row is None or getattr(row, "id", None) != session_id:
                db = SessionLocal()
                try:
                    row = db.query(DbSession).filter(DbSession.id == session_id).first()
                finally:
                    db.close()
            candidate = row if row is not None else self.sessions.get(session_id)
            allowed = (owns(candidate, owner) if owner else
                       candidate is not None and not getattr(candidate, "owner", None)
                       and not getattr(candidate, "owner_id", None))
            if not allowed:
                raise KeyError(f"Session {session_id} not found")
        if session_id not in self.sessions:
            self._load_session_from_db(session_id)

        # Keep model/endpoint metadata fresh. Endpoint deletion can clear the
        # DB row while a session object is still cached in RAM. Refreshing first
        # also exposes the authoritative message count before completeness is
        # checked. `P23-07`: the same read marks the chat used (`touch`).
        self.sync_session_metadata(session_id, touch=True, row=row)

        cached = self.sessions[session_id]
        cached_count = len(cached.history or [])
        stored_count = int(getattr(cached, "message_count", 0) or 0)
        if cached_count < stored_count:
            self._load_session_from_db(session_id)

        return self.sessions[session_id]

    # `P23-07` (`PERF-M-14`, the session half `fx-chat` filed as its
    # `B1201`). `get_session` cost four statements a call — the metadata
    # refresh read the row and counted the messages, then `_touch_session` read
    # the row again and wrote `last_accessed` — and the routes call it several
    # times a request (the context route four), so every chat open wrote the
    # row as many times. `last_accessed` orders the boot cache and the agent's
    # chat list; a minute is fine-grained enough for both. So the refresh's own
    # read now carries the touch, and the write happens once a minute at most:
    # two statements a call.
    TOUCH_EVERY_S = 60

    def _touch_row(self, db_session, db) -> None:
        now = datetime.now(timezone.utc)
        last = getattr(db_session, "last_accessed", None)
        if last is not None:
            seen = last.replace(tzinfo=None) if last.tzinfo else last
            if (now.replace(tzinfo=None) - seen).total_seconds() < self.TOUCH_EVERY_S:
                return
        if db_session in db:
            db_session.last_accessed = now
        else:
            # `B1201`: a row the caller read in its own (closed) database
            # session is not this transaction's to flush; the stamp is written
            # by id, still once a minute at most.
            db.query(DbSession).filter(DbSession.id == db_session.id).update(
                {DbSession.last_accessed: now}, synchronize_session=False)
        db.commit()

    def sync_session_metadata(self, session_id: str, *, touch: bool = False,
                              row=None) -> bool:
        """Refresh non-message session fields from the DB into the cached object.

        ``message_count`` is reconciled against the real ``chat_messages`` rows
        rather than copied from the denormalized ``sessions.message_count``
        column. That column drifts in normal operation — ``_persist_message``
        swallows a failed insert but ``add_message`` has already appended in
        memory, so the next successful persist writes rows+1, and a persist for
        an uncached session writes 0. Hydration keys off this number: a
        drifted-high column would reload the whole transcript on every warm
        read, and a drifted-low one would leave the model a truncated one.

        ``row`` (`B1201`): the chat's row as the caller just read it, used in
        place of reading it here.
        """
        session = self.sessions.get(session_id)
        if session is None:
            return False
        db = _session_db(session_id, SessionLocal, row=row)
        try:
            if row is not None and getattr(row, "id", None) == session_id:
                db_session = row
            else:
                db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session is None:
                return False
            headers = db_session.headers
            if isinstance(headers, str):
                try:
                    headers = json.loads(headers)
                except json.JSONDecodeError:
                    headers = {}
            session.name = db_session.name
            session.endpoint_url = db_session.endpoint_url or ""
            session.model = db_session.model or ""
            session.headers = headers or {}
            session.rag = db_session.rag
            session.archived = db_session.archived
            session.owner = getattr(db_session, "owner", None)
            session.is_important = getattr(db_session, "is_important", False) or False
            session.message_count = (
                db.query(DbChatMessage)
                .filter(DbChatMessage.session_id == session_id)
                .count()
            )
            if touch:
                try:
                    self._touch_row(db_session, db)
                except Exception as e:  # the refresh stands; the stamp waits
                    logger.error(f"Error updating last_accessed: {e}")
                    db.rollback()
            return True
        except Exception as e:
            logger.error(f"Error syncing session metadata {session_id}: {e}")
            return False
        finally:
            db.close()

    def _load_session_from_db(self, session_id: str):
        """Hydrate a single session (with messages) from the database."""
        db = _session_db(session_id, SessionLocal)
        try:
            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session is None:
                raise KeyError(f"Session {session_id} not found")

            session = self._db_to_session(db_session, db)
            if session:
                self.sessions[session_id] = session
            else:
                # No messages — fall back to metadata-only entry so callers
                # don't crash on KeyError for empty sessions.
                meta = self._db_to_session_meta(db_session)
                if meta is None:
                    raise KeyError(f"Session {session_id} could not be loaded")
                self.sessions[session_id] = meta

        except KeyError:
            raise
        except Exception as e:
            logger.error(f"Error loading session {session_id}: {e}")
            raise
        finally:
            db.close()

    def _touch_session(self, session_id: str):
        """Update last_accessed timestamp."""
        db = SessionLocal()
        try:
            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session:
                db_session.last_accessed = datetime.now(timezone.utc)
                db.commit()
        except Exception as e:
            logger.error(f"Error updating last_accessed: {e}")
            db.rollback()
        finally:
            db.close()

    def create_session(
        self,
        session_id: str,
        name: str,
        endpoint_url: str,
        model: str,
        rag: bool = False,
        owner: str = None,
        labels=None,
    ) -> Session:
        """Create a new session and save to database.

        `B2411`. *labels* (label keys) make it a labeled chat in the same
        transaction: its labels, its sealed flag and its data key, or nothing
        at all when a label is refused (`label_policy.LabelRefused`)."""
        db = SessionLocal()
        try:
            db_session = DbSession(
                id=session_id,
                name=name,
                endpoint_url=endpoint_url,
                model=model,
                rag=rag,
                headers={},
                owner=owner,
                created_at=datetime.now(timezone.utc),
                updated_at=datetime.now(timezone.utc)
            )
            db.add(db_session)
            label_set = None
            if labels:
                db.flush()
                from src.chat_labels import apply_at_creation
                label_set = apply_at_creation(db, db_session, labels)
                # `B2427`: an air-gapped label set's chat lives in its compartment.
                from core.label_stores import place_new_chat
                place_new_chat(db, db_session)
            db.commit()
            if label_set:
                from src.events import record_label_audit
                from src.label_policy import parse_set
                record_label_audit("create", owner=owner, session_id=session_id,
                                   labels=parse_set(label_set), actor=owner or "user")

            session = Session(
                id=session_id,
                name=name,
                endpoint_url=endpoint_url,
                model=model,
                rag=rag,
                headers={},
                owner=owner,
                label_set=label_set or "",
            )

            self.sessions[session_id] = session
            return session

        except Exception as e:
            db.rollback()
            logger.error(f"Error creating session: {e}")
            raise
        finally:
            db.close()

    def delete_session(self, session_id: str) -> bool:
        """Permanently delete a session and all its messages."""
        db = SessionLocal()
        compartment = None
        try:
            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            compartment = getattr(db_session, "compartment", None) if db_session is not None else None
            from src import nobody_mode
            if db_session is not None and nobody_mode.is_nobody_session_name(db_session.name):
                # `B2097`. A Nobody chat keeps nothing, so what it left goes
                # with it — pictures and their rows, documents rather than
                # detached into the Library, messages, and its transcript.
                nobody_mode.forget_session(db, session_id)
            else:
                try:
                    from src.session_image_cleanup import cleanup_session_images
                    cleanup_session_images(session_id, db=db)
                except Exception as e:
                    logger.warning(f"Image cleanup failed while deleting session {session_id}: {e}")

                # Detach documents so they survive as orphans in the library
                db.query(DbDocument).filter(DbDocument.session_id == session_id).update(
                    {DbDocument.session_id: None}, synchronize_session=False
                )

                # Delete messages
                db.query(DbChatMessage).filter(DbChatMessage.session_id == session_id).delete()

            # `B2405`: its tags and their history go with it.
            from src.chat_tags import forget_chat
            forget_chat(db, session_id)
            # `B2561`: and the copies of it its owner shared, with their shares.
            from src.chat_snapshots import chat_gone
            chat_gone(db, session_id, getattr(db_session, "owner", None))
            # `B2562`: and everyone the chat let in; what they wrote goes with it.
            from src.chat_participants import chat_gone as _no_one_in_it
            _no_one_in_it(db, db_session, getattr(db_session, "owner", None))
            # `B2411`: a labeled chat's key is shredded with it, so any copy
            # of its sealed messages (a backup) stops opening.
            shredded_labels = None
            if db_session is not None and getattr(db_session, "label_set", None):
                from src.label_crypto import shred
                from src.label_policy import parse_set
                shred(db, session_id)
                shredded_labels = parse_set(db_session.label_set)

            # Delete session
            if db_session:
                db.delete(db_session)

            # Drop the in-memory copy even when there is no DB row. A "ghost"
            # session lives only here (never persisted, or its row was removed
            # out-of-band); without this it can never be cleared and keeps
            # 404ing on every operation (issue #1044).
            removed_in_memory = self.sessions.pop(session_id, None) is not None

            if db_session or removed_in_memory:
                # Commit the document-detach / message-delete above (a no-op when
                # the ghost had no rows) together with the session delete.
                db.commit()
                logger.info(f"Deleted session {session_id}")
                # `B2427`: and its rows in its compartment. Its key is already
                # shredded, so what a failure here leaves cannot be read.
                _forget_compartment_chat(db.get_bind(), session_id, compartment)
                if shredded_labels:
                    from src.events import record_label_audit
                    record_label_audit("delete", owner=getattr(db_session, "owner", None),
                                       session_id=session_id, labels=shredded_labels,
                                       detail={"shredded": True})
                # `P9-15c`: its messages leave the search-by-meaning index too.
                try:
                    from src.chat_vector import chat_index
                    chat_index().forget_session(session_id)
                except Exception:  # noqa: BLE001 — a hit is read back through the DB anyway
                    pass
                return True
            return False

        except Exception as e:
            logger.error(f"Error deleting session: {e}")
            db.rollback()
            return False
        finally:
            db.close()

    # ------------------------------------------------------------------
    # Session updates
    # ------------------------------------------------------------------

    def update_session_name(self, session_id: str, name: str):
        """Update session name."""
        if session_id not in self.sessions:
            return

        db = SessionLocal()
        try:
            db_session = db.query(DbSession).filter(DbSession.id == session_id).first()
            if db_session:
                db_session.name = name
                db_session.updated_at = datetime.now(timezone.utc)
                db.commit()
                self.sessions[session_id].name = name
        except Exception as e:
            db.rollback()
            logger.error(f"Error updating session name: {e}")
            raise
        finally:
            db.close()

    # (`B1470`: `archive_session` was here; `POST /api/session/{sid}/archive` does it.)

    # (`B1470`: `mark_important` was here; `POST /api/session/{id}/important` sets it.)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def list_page(self, username: Optional[str], *, limit: int = 100, offset: int = 0,
                  hidden_names=()) -> tuple:
        """`P23-07` (`PERF-M-5`). The sidebar's chats for one person, from the
        database: ``(rows, has_more)``.

        `/api/sessions` read `self.sessions`, which `load_sessions` fills at
        boot with the 100 most recently used chats **of every owner**, and
        filtered that by owner afterwards — measured on a world of 405 chats:
        100 listed and no way to the rest, and on a shared install a person
        whose chats were older than someone else's last 100 saw none. Now the
        owner filter and the cut are in the query, and the cut is a page.

        Kept from the cache's rules, so the list is the same list, longer:
          * a named person sees chats whose owner is exactly them (shared,
            owner-less rows were never listed for a signed-in person);
          * a chat is listed when it has a message, or when it was created or
            opened in this process (a new chat is in the list before its first
            message, as it always was);
          * archived chats and the hidden names are not listed.
        Ordered by last activity, newest first. The first page also carries
        every pinned chat, every chat in a folder and every tagged chat
        (`B2405`), wherever its activity falls: the sidebar counts a folder or
        a tag from what it holds, and a folder's × deletes what it holds — a
        folder half loaded would be counted and deleted half.
        """
        from sqlalchemy import or_

        limit = max(1, int(limit))
        offset = max(0, int(offset))
        db = SessionLocal()
        try:
            q = db.query(DbSession).filter(DbSession.archived == False)  # noqa: E712
            if username:
                q = q.filter(_owned(DbSession, username))
            hidden = [n for n in hidden_names if n]
            if hidden:
                q = q.filter(func.trim(func.coalesce(DbSession.name, "")).notin_(hidden))
            known = [sid for sid, s in self.sessions.items()
                     if not username or s.owner == username]
            listed = DbSession.messages.any()
            # `B2427`: a chat in a compartment has its messages there.
            listed = or_(listed, DbSession.compartment.isnot(None))
            if known:
                listed = or_(listed, DbSession.id.in_(known))
            q = q.filter(listed)
            recency = func.coalesce(DbSession.last_message_at, DbSession.updated_at, DbSession.created_at)
            rows = q.order_by(recency.desc(), DbSession.id).offset(offset).limit(limit + 1).all()
            has_more = len(rows) > limit
            rows = rows[:limit]
            if offset == 0:
                on_page = [r.id for r in rows]
                # `B2405`: and every tagged chat, so "By tag" counts a tag's
                # chats whole, as a folder's are.
                from core.database import ChatTag
                kept = or_(DbSession.is_important == True,  # noqa: E712
                           func.coalesce(DbSession.folder, "") != "",
                           DbSession.id.in_(db.query(ChatTag.session_id)))
                extra = q.filter(kept)
                if on_page:
                    extra = extra.filter(DbSession.id.notin_(on_page))
                rows.extend(extra.order_by(recency.desc(), DbSession.id).all())
            return [self._db_to_session_meta(r) for r in rows], has_more
        finally:
            db.close()

    # (`B1510`: `get_sessions_for_user` was here. It filtered `self.sessions` —
    # the boot cache of the newest 100 chats of every owner — by owner, and
    # after `B1224` moved Tidy and the agent's `list_sessions` to `list_page`
    # nothing called it. A person's chats are `list_page`'s answer; a second
    # door that answered from the cache is how both of those were wrong.)

    def save_sessions(self):
        """No-op for DB compatibility."""

    def ensure_task_session(self, session_id: str, name: str, endpoint_url: str, model: str, owner: str = None, task: object = None) -> Session:
        """Create a task session if it doesn't exist, or return the existing one.

        Unlike create_session, this checks the cache first and does NOT
        overwrite an existing in-memory session. The task scheduler must
        use this instead of direct dict assignment.
        """
        if session_id in self.sessions:
            return self.sessions[session_id]

        # `B1140`. "If it doesn't exist" asked the cache only. The scheduler
        # writes a task's chat row itself (in the Tasks folder, which
        # `create_session` does not set) and then asks here, so the row was
        # inserted a second time: every first run of a Prompt task or step
        # logged "Error creating session: … UNIQUE constraint failed:
        # sessions.id" at ERROR, raised into a bare `except`, and left the
        # cache empty. A row already stored is loaded, not made again.
        db = SessionLocal()
        try:
            stored = db.query(DbSession.id).filter(DbSession.id == session_id).first() is not None
        finally:
            db.close()
        if stored:
            self._load_session_from_db(session_id)
            session = self.sessions[session_id]
        else:
            session = self.create_session(session_id, name, endpoint_url, model, owner=owner)
        if task is not None:
            task.session_id = session_id
        return session

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    # (`B1470`: `cleanup_empty_sessions` was here; Settings → System's cleanup
    # (`/api/cleanup`, `src/session_cleanup`) is the one that runs.)
