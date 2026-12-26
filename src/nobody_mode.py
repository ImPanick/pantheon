# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2097`. Nobody mode keeps nothing.

The button says *"Nobody — no memory, nothing saved"* (`static/index.html`),
and the owner's ruling is that it means it: *"Nobody mode is 'incognito' which
should 'discard' everything in that session."* Until this module the chat's
own transcript was the only thing it kept out of storage. A picture made in
Nobody was written to disk and to the Gallery with its prompt, and the prompt
logged; the agent could write a document, a note, a calendar event, a task, a
todo list or a research report; an uploaded photo went into the Gallery; a
reply read aloud went into the speech cache; and every tool call's first line
went into the log.

One rule, in one place, and two ways it is applied:

* **What the agent may not reach** (`withheld_writes`): every tool whose
  registered effect is ``write_private`` — a write into what Pantheon keeps
  for the person (`src/tool_capabilities.py`) — beside the reads of their
  memory, past chats, skills and sessions this mode always withheld (listed
  where they always were, `routes/chat_routes.py`). Derived from the effects
  register, so a write tool added later is withheld without anyone
  remembering this list. ``generate_image`` and ``edit_image`` are the
  exceptions: they run, keeping nothing (below), because a picture shown and
  not saved is what Nobody can honestly offer.
* **What a writer does when it runs anyway** (`keeps_nothing`): the turn sets
  a flag (`turn_scope`) that the writers on its path ask — the image maker
  returns its picture as data instead of a file, the speech cache, the upload
  promotions and the event log keep nothing of it.

And when the chat ends, `forget_session` takes whatever an older build left
behind with it, instead of detaching it into the Library.
"""
from __future__ import annotations

import base64
import contextvars
import logging
from contextlib import contextmanager
from dataclasses import dataclass, fields
from typing import Iterator, Optional

logger = logging.getLogger(__name__)

#: What the browser names a Nobody chat (`static/js/sessions.js`), and the
#: name an older build used. The startup purge (`app.py`) already went by
#: these; now every reader does.
NOBODY_SESSION_NAMES = ("Nobody", "Incognito")

#: Write tools that still run in Nobody, because they keep nothing there: a
#: picture made or edited is shown in the chat as data, with no file and no
#: Gallery row (`src/ai_interaction.py`, `src/tools/image.py`). `edit_image`
#: is also the name the direct image path asks about for an attached photo
#: (`B1814`), so withholding it would refuse that edit outright.
KEPT_RUNNING = frozenset({"generate_image", "edit_image"})

#: Said to the model in place of a picture's data (`format_tool_result`).
SHOWN_NOT_SAVED = "(shown to the person in this chat; Nobody mode saves no file)"

@dataclass(frozen=True)
class TurnPolicy:
    """`B2400`. What a turn may keep and share, one flag for each thing it
    could leave behind or reach outside its own chat.

    Nobody mode was one boolean that thirty gates read, each for its own
    reason. A labeled chat (Health, Legal, Confidential, ...) needs most of
    Nobody's "shares nothing" and the opposite of its "keeps nothing": its
    history is kept, sealed. So the boolean became this: every gate reads the
    flag it means, and Nobody is the policy with every flag off.

      keeps_history          the chat's own transcript is written to storage
      seals_history          what is kept is sealed (labels, `labels-1`)
      shared_memory_read     the person's shared memory is read into the turn
      shared_memory_write    the turn's words can become shared memory
      skill_learning         the shared skill library is read, and learned into
                             (extraction, teacher escalation)
      rag                    personal documents are retrieved into the turn
      style_profile          the turn feeds the person's writing-style profile
      webhooks               the turn's words leave on a webhook
      gallery                a picture or upload is promoted to the Gallery
      library                an attachment becomes a Library document
      tts_cache              speech is cached on disk
      vision_cache           a photo's description is cached on disk
      cross_chat_tools       tools that read or start other chats (search_chats,
                             read_chat, sessions, Apollo, fleet)
      external_side_effects  tools that act outside Pantheon or leave a trace
                             (writes, code, MCP servers that are not read-only)
      log_user_text          the person's words and a tool's arguments may be
                             written to the server log
      other_spaces           the turn may reach what is outside its own Apollo
                             space (`B2944`; off inside an airgap)
    """

    keeps_history: bool = True
    seals_history: bool = False
    shared_memory_read: bool = True
    shared_memory_write: bool = True
    skill_learning: bool = True
    rag: bool = True
    style_profile: bool = True
    webhooks: bool = True
    gallery: bool = True
    library: bool = True
    tts_cache: bool = True
    vision_cache: bool = True
    cross_chat_tools: bool = True
    external_side_effects: bool = True
    log_user_text: bool = True
    other_spaces: bool = True

    def stricter(self, other: "TurnPolicy") -> "TurnPolicy":
        """Both policies at once: a thing is allowed only if both allow it, and
        sealing holds if either seals. Two scopes never loosen each other."""
        merged = {}
        for f in fields(self):
            a, b = getattr(self, f.name), getattr(other, f.name)
            merged[f.name] = (a or b) if f.name == "seals_history" else (a and b)
        return TurnPolicy(**merged)


#: An ordinary chat: everything as it always was.
OPEN = TurnPolicy()
#: A labeled chat: history kept and sealed, nothing shared outward.
KEPT_APART = TurnPolicy(
    keeps_history=True, seals_history=True,
    shared_memory_read=False, shared_memory_write=False, skill_learning=False,
    rag=False, style_profile=False, webhooks=False, gallery=False, library=False,
    tts_cache=False, vision_cache=False, cross_chat_tools=False,
    external_side_effects=True, log_user_text=False,
)
#: `B2944`. A chat inside an airgapped Apollo space: "shares nothing in or
#: out". It is kept like any chat and keeps Apollo's own tool, whose lines
#: have a store of their own there (`src/apollo/knows.py`); what the person's
#: other chats teach and learn does not cross its edge.
INSIDE_AN_AIRGAP = TurnPolicy(
    shared_memory_read=False, shared_memory_write=False, skill_learning=False,
    rag=False, style_profile=False, webhooks=False, gallery=False, library=False,
    tts_cache=False, vision_cache=False, log_user_text=False, other_spaces=False,
)
#: The tools that read or write the person's shared memory, their skills or
#: another chat: withheld from work inside an airgap.
REACHES_OTHER_SPACES = frozenset({
    "manage_memory", "manage_skills", "use_skill",
    "search_chats", "read_chat", "list_sessions", "create_session", "manage_session",
    "send_to_session", "chat_with_model", "manage_rag", "app_api",
})
#: Nobody: every flag off. History is held only in the request-local
#: transcript, which ends with the chat.
KEEPS_NOTHING = TurnPolicy(**{f.name: False for f in fields(TurnPolicy)})

_turn_policy: contextvars.ContextVar[TurnPolicy] = contextvars.ContextVar(
    "pantheon_turn_policy", default=OPEN
)


def current_policy() -> TurnPolicy:
    """The policy of the work running now (`OPEN` outside any turn), made
    stricter by the labels an Apollo run has read so far (`B2429`,
    `src/apollo/label_scope.py`): a read inside a tool call widens the turn
    that made it, not a copy."""
    policy = _turn_policy.get()
    from src.apollo.label_scope import held_policy
    held = held_policy()
    return policy.stricter(held) if held is not None else policy


def policy_of(incognito: bool = False) -> TurnPolicy:
    """The policy a gate goes by: the turn's, made Nobody's when the caller
    says this is a Nobody turn. Only ever stricter than the turn's own, so a
    caller that passes ``incognito=False`` inside a stricter scope stays inside
    it."""
    policy = current_policy()
    return policy.stricter(KEEPS_NOTHING) if incognito else policy


def session_policy(sess) -> TurnPolicy:
    """The policy the server gives a chat from what is stored about it, never
    from what a client sends: a chat named as Nobody's keeps nothing, and a
    labeled chat keeps its history sealed and shares nothing outward
    (`B2411`). A client's ``incognito`` can only add to it.

    *sess* is a database row, a cached session or a dict. A cached session
    does not carry its labels, so they are read from the database by id; a
    read that fails treats the chat as labeled, which only ever withholds."""
    def _get(name):
        value = getattr(sess, name, None)
        if value is None and isinstance(sess, dict):
            value = sess.get(name)
        return value

    if is_nobody_session_name(_get("name")):
        return KEEPS_NOTHING
    label_set = _get("label_set")
    if label_set is None and _get("id"):
        label_set = _stored_label_set(_get("id"))
    policy = KEPT_APART if label_set else OPEN
    return policy.stricter(INSIDE_AN_AIRGAP) if inside_an_airgap(_get("id"), _get("owner")) else policy


def inside_an_airgap(session_id, owner) -> bool:
    """`B2944`. Whether a chat is inside an airgapped Apollo space. A read that
    fails is answered yes, which only ever withholds."""
    if not session_id or not owner:
        return False
    try:
        from core.database import SessionLocal
        from src.apollo.spaces import edge_of_chat
        db = SessionLocal()
        try:
            return edge_of_chat(db, owner, session_id) is not None
        finally:
            db.close()
    except Exception as e:
        logger.warning("Apollo space read failed for a chat, treating it as airgapped: %s",
                       e.__class__.__name__)
        return True


def _stored_label_set(session_id: str):
    """A chat's stored label set (`""` for none); a failed read is answered
    as labeled."""
    try:
        from core.database import SessionLocal, Session as DbSession
        db = SessionLocal()
        try:
            row = db.query(DbSession.label_set).filter(DbSession.id == session_id).first()
            return (row[0] or "") if row else ""
        finally:
            db.close()
    except Exception as e:
        logger.warning("label read failed for a chat, treating it as labeled: %s",
                       e.__class__.__name__)
        return "unknown"


def keeps_nothing() -> bool:
    """Whether the work running now is a Nobody turn's: it keeps no history."""
    return not current_policy().keeps_history


@contextmanager
def turn_scope(policy) -> Iterator[None]:
    """Run the work inside under *policy*, made stricter than any scope it is
    already in. ``True`` is Nobody (`KEEPS_NOTHING`) and ``False`` adds nothing,
    so a caller that still passes the old flag keeps its meaning.

    A task or a worker thread started inside inherits the policy (`asyncio`
    copies the context), which is how a picture made in a task the stream
    awaits still knows."""
    if isinstance(policy, TurnPolicy):
        wanted = policy
    else:
        wanted = KEEPS_NOTHING if policy else OPEN
    token = _turn_policy.set(current_policy().stricter(wanted))
    try:
        yield
    finally:
        try:
            _turn_policy.reset(token)
        except ValueError:
            # Ended in another context (a streamed reply's generator closed
            # elsewhere); that context's copy goes with it.
            pass


def _leaves_a_trace() -> frozenset:
    """The effects a Nobody turn may not have: each leaves something behind
    once the chat is gone. Writing what Pantheon keeps (`B2097`), and — the
    owner's ruling, *"discard everything"* — writing the workspace, running
    code (which can write anything), acting outside Pantheon under the
    person's name, changing the install, and deleting."""
    from src.tool_capabilities import ToolEffect

    return frozenset({
        ToolEffect.WRITE_PRIVATE,
        ToolEffect.WRITE_WORKSPACE,
        ToolEffect.EXECUTE_CODE,
        ToolEffect.EXTERNAL_SIDE_EFFECT,
        ToolEffect.ADMIN_CHANGE,
        ToolEffect.DESTRUCTIVE,
    })


def withheld_writes() -> frozenset:
    """Every tool with an effect that leaves a trace (`_leaves_a_trace`), less
    the ones that run keeping nothing: what Nobody withholds beside its reads.
    An MCP server the person added is withheld by the agent loop, which knows
    its tools (`src/agent_loop.py`, as plan mode)."""
    from src.tool_capabilities import TOOL_CAPABILITIES

    from src.tool_execution import _MCP_TOOL_MAP

    trace = _leaves_a_trace()
    writes = {
        name for name, caps in TOOL_CAPABILITIES.items()
        if caps.effects & trace
    }
    bare = writes - KEPT_RUNNING
    # A built-in server's tool reaches the model by its bare name; the
    # qualified spelling of a withheld one is withheld with it, so neither
    # spelling is a way round (`mcp__rag__manage_rag`).
    qualified = {
        f"mcp__{server}__{tool}" for name, (server, tool) in _MCP_TOOL_MAP.items()
        if name in bare
    }
    return frozenset(bare | qualified)


def _reaches_outside() -> frozenset:
    """`B2427`. The effects a chat held inside Pantheon may not have: reading
    the public web, reaching the network, and acting outside under the
    person's name."""
    from src.tool_capabilities import ToolEffect

    return frozenset({
        ToolEffect.READ_PUBLIC,
        ToolEffect.BROKERED_NETWORK_READ,
        ToolEffect.NETWORK_EGRESS,
        ToolEffect.EXTERNAL_SIDE_EFFECT,
    })


def withheld_external() -> frozenset:
    """`B2427`. Every tool that reaches outside Pantheon (`_reaches_outside`):
    what a turn whose labels allow no outside tools withholds. A built-in
    server's tool goes by both spellings; an MCP server the person added is
    withheld whole by the agent loop (`internal_mcp_tools`)."""
    from src.tool_capabilities import TOOL_CAPABILITIES
    from src.tool_execution import _MCP_TOOL_MAP

    outside = _reaches_outside()
    bare = {name for name, caps in TOOL_CAPABILITIES.items() if caps.effects & outside}
    qualified = {
        f"mcp__{server}__{tool}" for name, (server, tool) in _MCP_TOOL_MAP.items()
        if name in bare
    }
    return frozenset(bare | qualified)


def internal_mcp_tools() -> frozenset:
    """`B2427`. The MCP tools a turn with no outside tools keeps: a built-in
    server's tools whose own effects stay inside Pantheon. Every other MCP
    tool, every tool of a server the person added among them, is withheld."""
    from src.tool_capabilities import TOOL_CAPABILITIES
    from src.tool_execution import _MCP_TOOL_MAP

    outside = _reaches_outside()
    return frozenset(
        f"mcp__{server}__{tool}" for name, (server, tool) in _MCP_TOOL_MAP.items()
        if name in TOOL_CAPABILITIES and not (TOOL_CAPABILITIES[name].effects & outside))


def is_nobody_session_name(name: Optional[str]) -> bool:
    return (name or "").strip() in NOBODY_SESSION_NAMES


_PICTURE_SIGNATURES = (
    (b"\x89PNG\r\n\x1a\n", "image/png"),
    (b"\xff\xd8\xff", "image/jpeg"),
    (b"GIF87a", "image/gif"),
    (b"GIF89a", "image/gif"),
)


def picture_data_url(raw: bytes) -> str:
    """A picture as a ``data:`` address the chat draws (`safeDisplayImageSrc`
    takes png, jpeg, gif and webp), for a picture that has no file."""
    mime = "image/png"
    for signature, kind in _PICTURE_SIGNATURES:
        if raw.startswith(signature):
            mime = kind
            break
    else:
        if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
            mime = "image/webp"
    return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"


def is_data_url(value) -> bool:
    return isinstance(value, str) and value.startswith("data:")


def forget_session(db, session_id: str) -> None:
    """Take a Nobody chat's leftovers with it: its pictures and their files,
    its documents and their versions, its messages, and its transcript held in
    memory. The caller deletes the chat's row and commits.

    A Nobody turn writes none of these now; this is for what an older build
    wrote, and for a session someone ends while a turn is still running."""
    from core.database import ChatMessage, Document, DocumentComment, DocumentVersion
    from src.session_image_cleanup import (
        _generated_image_path_for_cleanup,
        session_gallery_images,
    )

    for img in session_gallery_images(db, session_id):
        path = _generated_image_path_for_cleanup(img.filename) if img.filename else None
        if path is not None and path.exists():
            try:
                path.unlink()
            except OSError as exc:
                logger.warning("Could not remove a Nobody chat's picture: %s", exc)
        db.delete(img)

    doc_ids = [row[0] for row in db.query(Document.id).filter(Document.session_id == session_id).all()]
    if doc_ids:
        db.query(DocumentVersion).filter(DocumentVersion.document_id.in_(doc_ids)).delete(
            synchronize_session=False)
        db.query(DocumentComment).filter(DocumentComment.document_id.in_(doc_ids)).delete(
            synchronize_session=False)
        db.query(Document).filter(Document.id.in_(doc_ids)).delete(synchronize_session=False)

    db.query(ChatMessage).filter(ChatMessage.session_id == session_id).delete(
        synchronize_session=False)

    try:
        from routes.chat_helpers import forget_incognito_transcript
        forget_incognito_transcript(session_id)
    except Exception:  # noqa: BLE001 — the transcript also expires on its own
        pass
