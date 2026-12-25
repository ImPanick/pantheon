# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/upload_routes.py
import os
import re
import time
import json
import asyncio
import shutil
import uuid
import hashlib
import threading
from collections import OrderedDict
from pathlib import Path
from fastapi import APIRouter, Request, File, UploadFile, HTTPException, Form
from starlette.concurrency import run_in_threadpool
from typing import List, Optional
import logging
from core.middleware import require_operator
from core.database import (
    SessionLocal,
    ChatMessage as DbChatMessage,
    CalendarCal,
    CalendarEvent,
    Document,
    DocumentVersion,
    GalleryImage,
    Note,
    Session as DbSession,
)
from src.auth_helpers import effective_user, is_delegated_credential
from src.owner_identity import is_request_sentinel_owner
from src.env_flags import request_flag   # `B2097`
from src.attachment_refs import attachment_refs_from_metadata
# `P21-03`: the person's name for a file, and the download header that keeps it.
from src.file_names import attachment_disposition, upload_display_name
from src.constants import GENERATED_IMAGES_DIR
from src.upload_handler import (
    MAX_FILES_PER_REQUEST,
    UploadCleanupSafetyError,
    count_recent_uploads,
    extract_upload_ids,
    upload_path_matches_id,
)
# `P12-06`. The burst gate's two numbers, resolved through `P12`'s four layers
# rather than read off the handler as constants.
from src.upload_limits import (
    resolve_max_files_per_request,
    resolve_upload_burst_limit,
    resolve_upload_burst_window_seconds,
)
# `B103`: the SVG gate lives in one module so this route and the emoji route ask
# it the same question. Imported as the module as well, so the gate is resolved
# at call time and cannot be a second copy.
from src import svg_runtime
from src import brand_kits   # `B2559`
# `B232`: what the product can make of an uploaded file is one question with
# one answer, and this route is one of the three doors that has to carry it.
# `B404`: answered once, at save, and read off the upload's row
# (`upload_kind`); the probe is for a row saved before that (`probe_upload_kind`).
from src.upload_handler import probe_upload_kind, upload_kind
from src.svg_runtime import (
    MAX_PREVIEW_SVG_BYTES,
    SVG_REFUSAL_HEADER,
    SVG_REFUSAL_TEXT_HEADER,
    SVG_SECURITY_HEADERS,
    is_svg,
    svg_caption_text,
)

logger = logging.getLogger(__name__)

UPLOAD_RESPONSE_HEADERS = {"X-Content-Type-Options": "nosniff"}

# The types a browser takes for a script (WHATWG "JavaScript MIME type essence
# match", and the older spellings a client may have sent). An upload is served
# as plain text instead, which with `nosniff` is never one; the download keeps
# its name and its bytes.
_SCRIPT_TYPE = re.compile(r"(?i)^\s*(?:text|application)/(?:x-)?(?:java|ecma|j|live)script[\d.]*\s*(?:;|$)")


def _inert_type(mime: str) -> str:
    """The type an upload is served as: a script is served as the text it is."""
    return "text/plain" if _SCRIPT_TYPE.match(mime or "") else mime

# `B232`. Names the one verdict on the response so a client that already has an
# upload id can read it instead of testing the filename. `SVG_REFUSAL_HEADER` is
# the precedent: a decision the server has already made, published rather than
# re-derived in the browser.
UPLOAD_KIND_HEADER = "X-Upload-Kind"


# `B1820`. What a bearer token may do with uploads. A token is not its owner's
# browser (`B70`): only an admin mints one, so its owner is always an admin, and
# the owner gates below, which let an admin's browser reach any upload, would
# let any token do the same. A token needs an upload scope instead, named as
# `routes/api_token_routes.ALLOWED_SCOPES` names them: `chat` (a paired phone
# attaches a picture to a chat), or `documents:read` to read and
# `documents:write` to write. Running vision on a file reads it, as upstream
# has it.
UPLOAD_READ_SCOPES = frozenset({"chat", "documents:read", "documents:write"})
UPLOAD_WRITE_SCOPES = frozenset({"chat", "documents:write"})


def _write_thumbnail(path: str, thumb_path: str) -> None:
    """A preview of the picture at *path*, 320 pixels at most. Decoding a
    photograph takes a good part of a second, so this runs on a worker thread,
    and it is whole before it is there, so a second viewer never reads half."""
    from PIL import Image, ImageOps
    with Image.open(path) as im:
        im.draft("RGB", (640, 640))      # a JPEG is decoded no larger than this needs
        # iPhone / camera JPEGs encode rotation in EXIF rather than
        # the pixel data. Browsers honour that on the original via
        # image-orientation:from-image, but PIL strips EXIF when it
        # saves the JPEG thumb, leaving the pixels sideways. Bake
        # the rotation into the pixels before thumbnailing.
        im = ImageOps.exif_transpose(im)
        im.thumbnail((320, 320))
        if im.mode not in ("RGB", "L"):
            im = im.convert("RGB")
        tmp = f"{thumb_path}.{uuid.uuid4().hex}.tmp"
        try:
            im.save(tmp, "JPEG", quality=80)
            os.replace(tmp, thumb_path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)


def _token_upload_gate(request, file_owner: Optional[str] = None, *,
                       write: bool, check_owner: bool = True) -> None:
    """Refuse a bearer token what it may not do with an upload; anything that
    is not a token passes untouched.

    `B1820`. Asked before the browser's owner gate, which is unchanged. A token
    needs one of the scopes above (403, in `require_api_token_scope`'s words)
    and an owner (403), and reaches only its owner's own files: another
    person's file, or a row with no owner, answers 404, as it does for anyone
    else who may not see it.
    """
    if not is_delegated_credential(request):
        return
    wanted = UPLOAD_WRITE_SCOPES if write else UPLOAD_READ_SCOPES
    scopes = set(getattr(request.state, "api_token_scopes", None) or [])
    if not scopes & wanted:
        raise HTTPException(
            403, "API token missing required scope: " + " or ".join(sorted(wanted)))
    owner = getattr(request.state, "api_token_owner", None)
    if not owner or is_request_sentinel_owner(owner):
        raise HTTPException(403, "API token has no owner")
    if check_owner and (file_owner is None or file_owner != owner):
        raise HTTPException(404, "File not found")


# `B403`. The SVG preview gate's verdict, remembered per file version.
#
# The raster arm of `download_file` writes a thumbnail into `.thumbs/` once and
# serves it until the source is newer; the SVG arm read the file and ran the
# whole gate on **every** request — measured at 0.125 s for a 5 MiB export that
# passes and 0.545 s when `B300`'s tokenizer has to re-judge it, per request,
# per viewer, and a chip is re-requested on message renders. A refusal was the
# worst case by construction: it is `no-store` to the browser, so a refused
# 8 MiB file was re-scanned on every paint.
#
# The verdict is a pure function of the bytes, so this caches the verdict —
# a slug or `None`, a few bytes — not the bytes: the pass arm still has to send
# the file, and the read is not the expensive part (a SHA-256 of 5 MiB is about
# 10 ms against the gate's 125-545). Two keys: the bytes' digest, which is the
# only key a pass is ever read from — so a rewrite, whatever its timestamp,
# cannot inherit one — and the file's version as the filesystem names it
# (`realpath`, inode, size, `st_mtime_ns`), which a refusal is also kept under
# so a refused file is answered without being read. Process memory, bounded: a
# restart judges each file once more, and nothing on disk can claim a verdict
# the gate did not give (`Law 17`: the adversary here is the hostile document,
# and it cannot write this map).
_SVG_VERDICT_MAX = 512
_svg_verdicts: "OrderedDict[tuple, Optional[str]]" = OrderedDict()
_svg_verdicts_lock = threading.Lock()
# A picture is opened to all its pixels to make a small one, up to some 700 MB
# of them: two at a time, in a worker thread.
_making_thumbnails = threading.BoundedSemaphore(2)


def _svg_version_key(path: str, st) -> tuple:
    return (os.path.realpath(path), st.st_ino, st.st_size, st.st_mtime_ns)


def _svg_cached_verdict(key: tuple):
    """``(True, reason)`` for a version already judged, ``(False, None)``."""
    with _svg_verdicts_lock:
        if key in _svg_verdicts:
            _svg_verdicts.move_to_end(key)
            return True, _svg_verdicts[key]
    return False, None


def _svg_remember_verdict(key: tuple, reason: Optional[str]) -> None:
    with _svg_verdicts_lock:
        _svg_verdicts[key] = reason
        _svg_verdicts.move_to_end(key)
        while len(_svg_verdicts) > _SVG_VERDICT_MAX:
            _svg_verdicts.popitem(last=False)


def _upload_ids_from_persisted_text(value: object) -> set[str]:
    """Return canonical upload IDs embedded in persisted text.

    This covers attachment reference lines/URIs and the PDF source markers
    stored by the document editor. False positives are intentionally
    conservative: retaining an extra upload is safer than deleting referenced
    bytes.
    """
    return extract_upload_ids(value)


def _upload_ids_from_message_metadata(raw_metadata: object) -> set[str]:
    """Extract attachment IDs from a persisted chat metadata JSON value.

    Malformed metadata raises instead of being treated as an empty reference
    set. The admin cleanup route catches that failure and aborts cleanup.
    """
    if raw_metadata in (None, ""):
        return set()
    if isinstance(raw_metadata, str):
        metadata = json.loads(raw_metadata)
    else:
        metadata = raw_metadata
    if not isinstance(metadata, dict):
        raise ValueError("chat message metadata must be a JSON object")

    attachments = metadata.get("attachments")
    if attachments is not None:
        if not isinstance(attachments, list) or any(
            not isinstance(item, dict) for item in attachments
        ):
            raise ValueError("chat message attachments metadata is malformed")

    ids = {
        str(ref["attachment_id"])
        for ref in attachment_refs_from_metadata(metadata)
        if ref.get("attachment_id")
    }
    # Preserve canonical IDs even in older metadata shapes not normalized by
    # attachment_refs_from_metadata().
    ids.update(_upload_ids_from_persisted_text(json.dumps(metadata)))
    return ids


def _collect_persisted_upload_references() -> tuple[set[str], set[str]]:
    """Collect upload IDs/hashes still referenced by durable application data.

    The caller must treat any exception as an incomplete scan and fail closed.
    There is no distinct artifact table in the current schema; artifact-like
    attachment references persisted in chat/document text are covered by the
    canonical-ID scan.
    """
    referenced_ids: set[str] = set()
    referenced_hashes: set[str] = set()
    db = SessionLocal()
    try:
        for content, raw_metadata in db.query(
            DbChatMessage.content,
            DbChatMessage.meta_data,
        ).filter(DbChatMessage.sealed.isnot(True)).yield_per(500):
            referenced_ids.update(_upload_ids_from_persisted_text(content))
            referenced_ids.update(_upload_ids_from_message_metadata(raw_metadata))
        # `B2411`. A labeled chat's messages are sealed: they are opened and
        # counted, and one whose key is missing makes the scan incomplete, so
        # the caller keeps every upload rather than deleting one it shows.
        from src.label_crypto import iter_sealed_rows
        for _sid, _owner, content, raw_metadata in iter_sealed_rows(db):
            if content is None and raw_metadata is None:
                raise RuntimeError("a labeled chat's messages could not be opened")
            referenced_ids.update(_upload_ids_from_persisted_text(content))
            referenced_ids.update(_upload_ids_from_message_metadata(raw_metadata))

        for (content,) in db.query(Document.current_content).yield_per(500):
            referenced_ids.update(_upload_ids_from_persisted_text(content))

        for (content,) in db.query(DocumentVersion.content).yield_per(500):
            referenced_ids.update(_upload_ids_from_persisted_text(content))

        for filename, file_hash in db.query(
            GalleryImage.filename,
            GalleryImage.file_hash,
        ).yield_per(500):
            referenced_ids.update(_upload_ids_from_persisted_text(filename))
            if file_hash:
                referenced_hashes.add(str(file_hash))

        for image_url, color, content, items in db.query(
            Note.image_url,
            Note.color,
            Note.content,
            Note.items,
        ).yield_per(500):
            for value in (image_url, color, content, items):
                referenced_ids.update(_upload_ids_from_persisted_text(value))

        for (color,) in db.query(CalendarCal.color).yield_per(500):
            referenced_ids.update(_upload_ids_from_persisted_text(color))

        for color, description, location in db.query(
            CalendarEvent.color,
            CalendarEvent.description,
            CalendarEvent.location,
        ).yield_per(500):
            for value in (color, description, location):
                referenced_ids.update(_upload_ids_from_persisted_text(value))

        return referenced_ids, referenced_hashes
    finally:
        db.close()


def _run_reference_safe_cleanup(upload_handler) -> int:
    referenced_ids, referenced_hashes = _collect_persisted_upload_references()
    return upload_handler.cleanup_old_uploads(
        referenced_upload_ids=referenced_ids,
        referenced_upload_hashes=referenced_hashes,
    )

def _session_window(session_id: Optional[str], owner: Optional[str]) -> int:
    """`P2-08`. The proven context window of the model a chat is on, for the
    composer's meter — `0` when there is no such chat of this person's or the
    window is not proven, exactly as the turn itself reads it
    (`ChatHandler.preprocess_message`), so the meter and the message state one
    allowance. Blocking (a database read, and proving a window can ask the
    endpoint): call it off the event loop."""
    if not session_id or not isinstance(session_id, str):
        return 0
    db = SessionLocal()
    try:
        row = db.query(DbSession.endpoint_url, DbSession.model, DbSession.owner).filter(
            DbSession.id == session_id).first()
    finally:
        db.close()
    if row is None or (row.owner and row.owner != owner):
        return 0
    try:
        from src.model_context import budget_context_for_model
        return int(budget_context_for_model(row.endpoint_url or "", row.model or "", fallback=0) or 0)
    except Exception:
        return 0


def setup_upload_routes(upload_handler):
    """Setup upload routes with the provided handler"""
    # B53. This `APIRouter` used to be a module global, decorated by this
    # function and returned. Calling the function twice therefore registered
    # every route twice on one router, and FastAPI dispatches to the first
    # match — so the second call's handlers, and the manager they close over,
    # were silently ignored while the call appeared to succeed. Production
    # calls it once, so nothing was broken; two test files that each build a
    # router were not, and the suite's green depended on which ran first.
    router = APIRouter(prefix="/api/upload", tags=["upload"])


    def _upload_root() -> str:
        from src.constants import UPLOAD_DIR
        return os.path.realpath(getattr(upload_handler, "upload_dir", UPLOAD_DIR))

    def _path_inside_upload_dir(path: str) -> bool:
        try:
            return os.path.commonpath([_upload_root(), os.path.realpath(path)]) == _upload_root()
        except Exception:
            return False

    def _resolve_upload_path(file_id: str, info: dict | None = None) -> str:
        from src.constants import UPLOAD_DIR
        upload_root = getattr(upload_handler, "upload_dir", UPLOAD_DIR)
        # `P21-03`. Since the row, a file is stored as `<date>/<id>/<its own
        # name>`, so a walk for a file NAMED `<id>` no longer finds it. The
        # index row says where, and is believed only when the path is inside
        # the upload root and bound to this id by where it sits on disk
        # (`upload_path_matches_id`) — the same two conditions
        # `UploadHandler.reserve_upload` holds it to.
        stored = (info or {}).get("path") if isinstance(info, dict) else None
        if isinstance(stored, str) and stored and os.path.lexists(stored):
            if not _path_inside_upload_dir(stored):
                raise HTTPException(403, "Access denied")
            if upload_path_matches_id(stored, file_id) and os.path.isfile(stored):
                return stored
        direct = os.path.join(upload_root, file_id)
        if os.path.lexists(direct):
            if not _path_inside_upload_dir(direct):
                raise HTTPException(403, "Access denied")
            if os.path.isfile(direct):
                return direct
            raise HTTPException(404, "File not found")

        for root, _dirs, files in os.walk(upload_root, followlinks=False):
            if file_id not in files:
                continue
            path = os.path.join(root, file_id)
            if not _path_inside_upload_dir(path):
                raise HTTPException(403, "Access denied")
            if os.path.isfile(path):
                return path
            raise HTTPException(404, "File not found")

        # `P21-03`: the index row's path went stale (a moved data directory
        # keeps the old absolute paths), so look for the directory named for
        # the id — the handler's own walk, which never binds an id to a file
        # outside its directory.
        finder = getattr(upload_handler, "_find_upload_path", None)
        if callable(finder):
            found = finder(file_id, stored_name=(info or {}).get("stored_name")
                           if isinstance(info, dict) else None)
            if found and _path_inside_upload_dir(found):
                return found

        raise HTTPException(404, "File not found")

    def _valid_session_id_for_owner(db, session_id: str | None, owner: str | None) -> str | None:
        if not session_id:
            return None
        sess = db.query(DbSession).filter(DbSession.id == session_id).first()
        if not sess:
            return None
        if owner and sess.owner and sess.owner != owner:
            return None
        return session_id

    def _promote_chat_image_to_gallery(meta: dict, owner: str | None, session_id: str | None = None) -> str | None:
        """Make chat-uploaded images visible in Gallery without changing chat storage."""
        is_image_file = getattr(upload_handler, "is_image_file", None)
        if not callable(is_image_file):
            return None
        if not is_image_file(meta.get("name", ""), meta.get("mime", "")):
            return None

        source_path = meta.get("path")
        if not source_path or not os.path.isfile(source_path):
            return None

        db = SessionLocal()
        try:
            file_hash = meta.get("hash")
            if file_hash:
                q = db.query(GalleryImage).filter(
                    GalleryImage.file_hash == file_hash,
                    GalleryImage.is_active == True,  # noqa: E712
                )
                if owner:
                    q = q.filter(GalleryImage.owner == owner)
                existing = q.first()
                if existing:
                    return existing.id

            image_dir = Path(GENERATED_IMAGES_DIR)
            image_dir.mkdir(parents=True, exist_ok=True)
            ext = Path(meta.get("name") or source_path).suffix.lower()
            if ext not in {".png", ".jpg", ".jpeg", ".webp", ".gif"}:
                mime_ext = {
                    "image/png": ".png",
                    "image/jpeg": ".jpg",
                    "image/jpg": ".jpg",
                    "image/webp": ".webp",
                    "image/gif": ".gif",
                }.get(meta.get("mime", ""))
                ext = mime_ext or ".png"
            filename = f"{uuid.uuid4().hex[:12]}{ext}"
            dest_path = image_dir / filename
            shutil.copy2(source_path, dest_path)

            image_id = str(uuid.uuid4())
            db.add(GalleryImage(
                id=image_id,
                # The key stays `GENERATED_IMAGE_RE`'s hex name (`FORBIDDEN.md`
                # Part 2); `P21-03` puts the person's name beside it, where the
                # gallery already shows one, instead of its ASCII fold.
                filename=filename,
                prompt=upload_display_name(meta) or "Chat upload",
                model="chat-upload",
                owner=owner,
                session_id=_valid_session_id_for_owner(db, session_id, owner),
                file_hash=file_hash,
                width=meta.get("width"),
                height=meta.get("height"),
                file_size=meta.get("size"),
            ))
            db.commit()
            return image_id
        except Exception as e:
            db.rollback()
            logger.warning("Failed to add chat image upload to gallery: %s", e)
            return None
        finally:
            db.close()
    
    @router.post("")
    async def api_upload(
        request: Request,
        files: List[UploadFile] = File(...),
        session_id: Optional[str] = Form(None),
        incognito: Optional[str] = Form(None),
    ):
        """Upload files with enhanced security and organization.

        `B2097`. ``incognito`` is the composer saying the file is for a Nobody
        chat: it is saved for the turn to read and is not put in the Gallery.
        The file itself is referenced by nothing that is kept, so the upload
        sweep removes it once it is past its age."""
        # `B1820`. A token needs a write scope and an owner before anything is saved.
        _token_upload_gate(request, write=True, check_owner=False)
        if not isinstance(session_id, str):
            session_id = None
        keeps_nothing = request_flag(incognito if isinstance(incognito, str) else None)   # `B97`
        if not files:
            raise HTTPException(400, "No files uploaded")

        client_ip = request.client.host if request.client else "unknown"
        out = []
        rejected = []
        first_rejection: Optional[HTTPException] = None

        # Resolved once per request and reused by the save loop below. The role
        # layer of the limit resolution keys off it, so it has to be known
        # before the gate rather than per file.
        owner = effective_user(request)

        # Batch-size cap. The browser's MAX_FILES (static/js/fileHandler.js) is
        # advisory — it bounds the composer, not the endpoint — so bound the
        # request here too, before any bytes are written. Cheapest check first:
        # an oversized batch is rejected whole, with nothing left on disk.
        #
        # `P12-02`. `MAX_FILES_PER_REQUEST` was a constant the route closed
        # over; it is now the built-in default under a role profile and an
        # instance setting, resolved per request so a change lands without a
        # restart (`P12-03`'s property, held here rather than claimed). The
        # owner has to be known first, which is why this moved below it.
        max_files = int(resolve_max_files_per_request(
            owner, fallback=MAX_FILES_PER_REQUEST))
        if len(files) > max_files:
            raise HTTPException(
                400,
                f"Too many files in one request (max {max_files})",
            )

        # Per-IP upload BURST gate. Count genuine recent upload events — NOT the
        # number of files in this batch. The previous check summed over `files`,
        # so a single multi-file request counted itself as N uploads and tripped
        # the limit (issue #1346: "attach more than one file → the model doesn't
        # even see them"). save_upload still enforces the per-minute
        # sliding-window rate limit per file.
        #
        # `P12-06`. This was `upload_handler.max_concurrent_uploads`, a `3`
        # nobody could change without a rebuild, against a ten-second window
        # that was a default argument nobody passed. Both numbers resolve
        # through `role profile → instance setting → environment → built-in
        # default` now, per request, so an operator changes either without a
        # restart. The handler's own attribute is the built-in default, so a
        # handler configured in code keeps its number — including one that
        # only knows the old name, which is the shape of the stand-in in
        # `tests/test_upload_multifile.py`'s `_fake_handler`.
        #
        # The gate is not renamed to something it is not: it reads finished
        # uploads, so it is a burst limit, and the 429 below says which window
        # and which ceiling rather than claiming a concurrency this code has
        # never measured.
        handler_limit = getattr(
            upload_handler,
            "upload_burst_limit",
            getattr(upload_handler, "max_concurrent_uploads", None),
        )
        handler_window = getattr(
            upload_handler, "upload_burst_window_seconds", None
        )
        burst_limit = resolve_upload_burst_limit(
            owner, fallback=handler_limit,
        ).value
        burst_window = resolve_upload_burst_window_seconds(
            owner, fallback=handler_window,
        ).value

        recent_uploads = count_recent_uploads(
            upload_handler.upload_rate_log.get(client_ip, []),
            time.time(),
            window=burst_window,
        )

        if recent_uploads >= burst_limit:
            raise HTTPException(
                status_code=429,
                # `P23-05` (COPY-U-48): what happened, then what to do — and the
                # limit's real shape (`Law 10`: a burst over a window, never
                # "at once", which is the concurrency claim this replaced).
                detail=(f"Too many uploads: at most {burst_limit} every {burst_window} s. "
                        f"Wait a moment."),
            )
        
        for u in files:
            try:
                # Hashing, copying and probing up to the size limit's worth of
                # bytes: on a worker thread, so nobody else waits for it.
                meta = await run_in_threadpool(upload_handler.save_upload, u, client_ip, owner=owner)
                gallery_id = (None if keeps_nothing
                              else await run_in_threadpool(
                                  _promote_chat_image_to_gallery, meta, owner, session_id))
                item = {
                    "id": meta["id"],
                    # `P21-03`. What the chip, the markdown image's alt text and
                    # every later "open as document" read. Was `meta["name"]`,
                    # the ASCII fold (`Q3_Board_Pack_final_v2.pdf`).
                    "name": upload_display_name(meta),
                    "mime": meta["mime"],
                    "size": meta["size"],
                    "hash": meta["hash"],
                    "checksum_sha256": meta.get("checksum_sha256") or meta["hash"],
                    "uploaded_at": meta["uploaded_at"],
                    "created_at": meta.get("created_at") or meta["uploaded_at"],
                    "width": meta.get("width"),
                    "height": meta.get("height"),
                    "is_duplicate": meta.get("is_duplicate", False),
                    # `B232`. The composer used to answer this with a
                    # 38-extension regex of its own, in front of a backend that
                    # derives it. One field, three values, and the browser reads
                    # it instead of testing a name.
                    # `B404`: recorded by `save_upload`, not probed again.
                    "kind": upload_kind(meta),
                }
                if gallery_id:
                    item["gallery_id"] = gallery_id
                out.append(item)
            except HTTPException as e:
                # A per-file rejection must not abort the batch. save_upload()
                # charges upload_rate_limit once per file, so file N can 429
                # after files 1..N-1 are already written to disk and indexed —
                # re-raising here returned an error body while leaving those
                # bytes committed, and the browser (which reads `files`) threw
                # the successful ones away. Report the failures next to the
                # successes instead of discarding both.
                if first_rejection is None:
                    first_rejection = e
                logger.warning("Upload rejected for %s: %s", u.filename, e.detail)
                rejected.append({
                    "name": u.filename,
                    "status": e.status_code,
                    "error": str(e.detail),
                })
                continue
            except Exception as e:
                logger.error(f"Failed to process upload {u.filename}: {str(e)}")
                # Keep the response free of internal detail; the log has it.
                rejected.append({
                    "name": u.filename,
                    "status": 500,
                    "error": "Upload failed",
                })
                continue

        if not out:
            # Nothing was written, so there is no partial state to preserve:
            # surface the first per-file rejection verbatim (429/400/…) so a
            # single-file caller still gets the precise reason and status.
            if first_rejection is not None:
                raise first_rejection
            raise HTTPException(500, "All file uploads failed")

        response = {"files": out}
        if rejected:
            response["rejected"] = rejected
        # `P12-09`. What these attachments will cost the model's window, and the
        # budgets they count against — on the response to the request that
        # changed the answer, rather than on a GET endpoint nothing fetches
        # (`Law 13`: the unwired half does not merge, and
        # `.pantheon/check-unreachable.py` holds the ceiling that says so).
        #
        # The spend is not recomputed here: `build_user_content` runs on the
        # real path with its `budget_report` out-parameter, so the breakdown the
        # composer draws is the one the model will actually receive (`Law 14`,
        # `Law 20`). A failure here is a meter that could not be read, never a
        # failed upload — the files are already on disk.
        try:
            from src.context_budget import context_window_report
            from src.document_processor import build_user_content

            turn = {}
            # `P2-08`: measured against the window of the chat it was sent to.
            window = await asyncio.to_thread(_session_window, session_id, owner)
            # `B1580`: it reads every file and resolves the chat's model — off the loop.
            await asyncio.to_thread(
                build_user_content,
                "", [f["id"] for f in out], _upload_root(), upload_handler,
                owner=owner, budget_report=turn, window_tokens=window,
            )
            response["context_budget"] = context_window_report(owner, turn=turn)
        except Exception as exc:
            logger.warning("context budget preview failed: %s", exc)
        return response
    
    @router.post("/cleanup")
    async def manual_cleanup(request: Request):
        """Manually trigger cleanup of old uploads."""
        require_operator(request)
        try:
            cleaned_count = await asyncio.to_thread(
                _run_reference_safe_cleanup,
                upload_handler,
            )
        except UploadCleanupSafetyError:
            logger.exception("Upload cleanup aborted because index safety checks failed")
            raise HTTPException(
                503,
                "Upload cleanup aborted because upload index integrity could not be verified",
            )
        except Exception:
            logger.exception("Upload cleanup skipped because reference discovery failed")
            raise HTTPException(
                503,
                "Upload cleanup skipped because persisted references could not be verified",
            )
        return {"status": "success", "files_cleaned": cleaned_count}

    @router.get("/stats")
    async def upload_stats(request: Request):
        """Get statistics about uploaded files."""
        require_operator(request)
        try:
            return upload_handler.get_upload_stats()
        except Exception as e:
            logger.error(f"Failed to get upload stats: {e}")
            raise HTTPException(500, "Failed to get upload statistics")

    # `B401`. What the server would make of a file the browser has in hand and
    # has not uploaded — the Library's import, which stores a document, not an
    # upload, and so had no verdict: a binary the browser has no type for (a
    # `.wpd`, a `.pages`, a renamed `.zip`) went through `FileReader.readAsText`
    # and became a document of U+FFFD with "Imported 1 file". `B232` answered
    # the same question on the composer path because there is an upload there.
    # Here the first `TEXT_SNIFF_BYTES` are posted, written to a scratch file
    # under the name they came with, and asked the one probe every other door
    # asks (`probe_upload_kind` → `ingest_kind`) — so the browser never holds a
    # copy of `looks_like_text` (`Law 14`). Nothing is kept. A refusal carries
    # `unread_reason`, the phrase the chat's attachment note uses.
    @router.post("/kind")
    async def upload_kind_probe(request: Request, file: UploadFile = File(...)):
        """``{kind, reason}`` for a file's name and first bytes; nothing stored."""
        import tempfile
        from src.document_processor import (
            INGEST_KIND_BINARY, TEXT_SNIFF_BYTES, unread_reason,
        )
        effective_user(request)   # signed in: the middleware's gate, as every upload route
        head = await file.read(TEXT_SNIFF_BYTES)
        name = os.path.basename(str(file.filename or "")) or "file"
        ext = os.path.splitext(name.lower())[1]
        with tempfile.TemporaryDirectory(prefix="pantheon-kind-") as scratch:
            probe_path = os.path.join(scratch, "probe" + (ext if len(ext) <= 16 else ""))
            with open(probe_path, "wb") as fh:
                fh.write(head)
            kind = probe_upload_kind(probe_path, name)
            reason = unread_reason(probe_path, ext) if kind == INGEST_KIND_BINARY else ""
        return {"kind": kind, "reason": reason}

    def _svg_response(path: str, thumb: bool):
        """Serve an uploaded SVG: sanitised for a preview, intact for a download.

        `B103`, and the split is the whole point. A **preview** is the product
        choosing to render someone's markup, so it only ever carries bytes the
        shared gate passed and otherwise sends an empty image — the chip
        collapses instead of spinning, and the refused file is still on disk. A
        **download** is the person asking for their own file back, which
        `build_user_content`'s banner promises them in writing, so it is served
        whole. Both carry `src/svg_runtime.SVG_SECURITY_HEADERS` and an
        attachment disposition, which is what makes the intact one inert: a
        sandbox CSP allows no script in any context, and `attachment` means a
        direct navigation downloads rather than renders. An `<img>`, which is how
        both the chip and the lightbox load it, ignores the disposition and
        draws the picture.

        `B160` changed two things about the refusal arm and neither about the
        pass arm. **The preview allows an embedded `data:image` raster**, which
        is the majority of what `B103` was refusing: an Inkscape or Figma export
        with one bitmap in it carries `<image href="data:image/png;base64,…">`
        and lost its preview to the element name alone. **And a refusal is now
        drawn rather than blank** — the 1x1 told the person nothing, so a
        harmless diagram and a file carrying `<script>` produced the identical
        empty box. The reason is a slug from a fixed vocabulary; it is put on
        the response as `X-Preview-Refused` for anything that can read a header
        and drawn into the placeholder for the `<img>` that cannot.
        """
        from fastapi.responses import FileResponse, Response

        headers = {**UPLOAD_RESPONSE_HEADERS, **SVG_SECURITY_HEADERS,
                   "Content-Disposition": "attachment"}
        if not thumb:
            return FileResponse(path, media_type="image/svg+xml", headers=headers)
        # `B403`: a file already judged is not judged again (see
        # `_svg_verdicts`). A remembered refusal is answered from the file's
        # version (path, inode, size, mtime) without reading it at all —
        # refusing is fail-closed whatever the bytes are now. A pass is only
        # ever taken for the exact bytes about to be sent: those are read
        # anyway, and their digest is the key, so no rewrite can inherit one.
        # The gate is part of every key: a verdict is the gate's answer about
        # the bytes, and a different gate (a test's, a reloaded module's) has
        # given none yet.
        # Through the module, not a name bound at import time, so there is
        # demonstrably one gate in the process and this route reaches it.
        gate = svg_runtime.svg_refusal_reason
        try:
            version = (gate,) + _svg_version_key(path, os.stat(path))
        except OSError:
            version = None
        known, reason = _svg_cached_verdict(version) if version else (False, None)
        refused_before = known and reason is not None
        if not refused_before:
            try:
                with open(path, "rb") as fh:
                    content = fh.read(MAX_PREVIEW_SVG_BYTES + 1)
            except OSError as e:
                logger.warning(f"SVG preview read failed for {path}: {e}")
                content = b""
            digest = (gate, "sha256", hashlib.sha256(content).hexdigest())
            known, reason = _svg_cached_verdict(digest)
            if not known:
                reason = gate(
                    content, MAX_PREVIEW_SVG_BYTES, allow_data_images=True,
                    # `B300`. A hyperlink is not a beacon — nothing is fetched
                    # until a click, and inside an `<img>` there is no click —
                    # so a diagram whose boxes link to `https://` previews now.
                    # The widening is opt-in and only this caller takes it: the
                    # emoji route serves known-good line art and has nothing to
                    # gain (`B160`'s rule for `allow_data_images`, one row on).
                    allow_hyperlinks=True,
                )
                _svg_remember_verdict(digest, reason)
            if reason is not None and version is not None:
                _svg_remember_verdict(version, reason)
        if reason is not None:
            if not refused_before:
                logger.info("SVG preview refused (%s): %s", reason, path)
            return Response(
                svg_runtime.refused_preview_svg(reason),
                media_type="image/svg+xml",
                headers={**headers, "Cache-Control": "no-store",
                         SVG_REFUSAL_HEADER: reason,
                         # `B301`. An `<img>` can read neither a header nor the
                         # `<title>` of the SVG it draws, so the chip's
                         # accessible name was the filename and nothing else.
                         # The sentence travels here so the renderer can set it
                         # without a second request and without a second copy
                         # of the vocabulary.
                         SVG_REFUSAL_TEXT_HEADER:
                             svg_runtime.svg_refusal_sentence(reason)},
            )
        # `B302`. The last address in the file the allowlist never saw — a
        # DOCTYPE's `PUBLIC`/`SYSTEM` identifier — leaves here. The download
        # arm above still serves the file whole.
        return Response(svg_runtime.preview_bytes(content),
                        media_type="image/svg+xml", headers=headers)

    # `P12-09` / `B752`. What the attachments a composer is holding will cost the
    # model's window, for a turn assembled out of more than one upload request.
    #
    # `POST /api/upload` answers the same question for the files in *that*
    # request; a composer that uploaded twice, or that is showing the budget
    # before anything has been attached at all, has no request to read it off.
    #
    # Registered ABOVE `GET /{file_id}`, which is a catch-all FastAPI matches in
    # declaration order (`B53`, same router) — below it, `context-budget` would
    # resolve as a file id and answer 400.
    #
    # **It lands in the same commit as its caller and could not land before it.**
    # `.pantheon/check-unreachable.py` holds a ceiling of 90 routes with no
    # frontend caller; this route alone took it to 91 and the gate went red when
    # `P12-09`'s backend half tried to ship on its own. `Law 13` says the unwired
    # half does not merge, and the checker was right: the only legitimate caller
    # is a composer in `static/`, and that composer is in this commit
    # (`static/js/fileHandler.js`, `refreshContextMeter`).
    #
    # The spend is never recomputed here: `build_user_content` runs with its
    # `budget_report` out-parameter, so what the meter draws is what the model
    # would actually receive (`Law 14`). With no ids it still runs, and the
    # answer is a measured zero rather than an unmeasured blank — "no
    # attachments in this message" and "nobody counted" are different things to
    # draw (`Law 10`).
    @router.get("/context-budget")
    async def upload_context_budget(request: Request, ids: str = "", session: str = ""):
        """The composer's context breakdown for a set of uploaded attachments.

        `P2-08`: `session` is the chat the composer is in, so the allowance is
        the one that chat's model's window gives (`_session_window`)."""
        from src.context_budget import context_window_report
        from src.document_processor import build_user_content

        # A token reads its owner's files here only with a scope that reads them.
        _token_upload_gate(request, write=False, check_owner=False)
        owner = effective_user(request)
        wanted = [part.strip() for part in str(ids or "").split(",") if part.strip()]
        # Ownership is enforced one layer down: `build_user_content` resolves
        # every id through `upload_handler.resolve_upload(fid, owner=owner)`, so
        # somebody else's id measures as nothing rather than as a leak.
        valid = [fid for fid in wanted if upload_handler.validate_upload_id(fid)]
        turn: dict = {}
        window = await asyncio.to_thread(_session_window, session or None, owner)
        # `B1580`: as on upload — it reads every file, so not on the event loop.
        await asyncio.to_thread(
            build_user_content,
            "", valid, _upload_root(), upload_handler,
            owner=owner, budget_report=turn, window_tokens=window,
        )
        return context_window_report(owner, turn=turn)

    @router.get("/{file_id}")
    async def download_file(request: Request, file_id: str, thumb: int = 0):
        """Serve an uploaded file by its ID. `?thumb=1` returns a small cached
        JPEG thumbnail for images (used by chat attachment previews) so the
        client isn't downloading the full-resolution photo just to show it tiny."""
        if not upload_handler.validate_upload_id(file_id):
            raise HTTPException(400, "Invalid file ID")
        import mimetypes as _mt
        # Look up original filename and owner from uploads.json
        original_name = file_id
        display = file_id
        # _load_upload_index() tolerates a missing/corrupt uploads.json (it falls
        # back to the .bak sibling, then to {}), so a truncated DB degrades to
        # "no metadata" instead of a 500 from an unhandled JSONDecodeError.
        db = upload_handler._load_upload_index()
        info = next((fi for fi in db.values() if fi.get("id") == file_id), None)
        if info:
            # `original_name` here is the row's ASCII `name`, and it keeps the
            # job it had: the SVG gate and the kind probe below read it, so a
            # readable name changes no security decision. `display` (`P21-03`)
            # is only what the download is called.
            original_name = info.get("name", file_id)
            display = upload_display_name(info) or original_name
        auth_mgr = getattr(request.app.state, "auth_manager", None)
        auth_configured = bool(auth_mgr and auth_mgr.is_configured)
        current_user = effective_user(request)
        file_owner = info.get("owner") if info else None
        _token_upload_gate(request, file_owner, write=False)   # `B1820`; HEAD comes here too
        if auth_configured:
            if not current_user:
                raise HTTPException(403, "Access denied")
            # `B2559`: or shared with them through a grant (a brand kit's logo),
            # which is a database read, so off the event loop.
            if file_owner != current_user and not auth_mgr.is_admin(current_user):
                if not await asyncio.to_thread(brand_kits.file_shared_with, auth_mgr, current_user,
                                               file_id, file_owner):
                    raise HTTPException(404, "File not found")
        path = _resolve_upload_path(file_id, info)
        mime = (info or {}).get("mime") or _mt.guess_type(path)[0] or "application/octet-stream"
        from fastapi.responses import FileResponse
        # `B103`. SVG before PIL, because PIL cannot parse SVG: `image/svg+xml`
        # satisfies the `startswith("image/")` test below, `Image.open` raises
        # `UnidentifiedImageError`, and the except-branch then fell through and
        # served the original file. So the preview a person sees today is the raw
        # SVG, arrived at by an exception handler rather than by a decision, and
        # carrying none of the headers this product already applies to every
        # other SVG it serves (`routes/emoji_routes.py`). Same bytes either way
        # for a file that passes the check — the difference is that refusing is
        # now possible.
        # `P21-03`: asked of both names, so a readable name can only widen the
        # SVG gate — `x.svg` is SVG however its ASCII fold came out.
        if is_svg(original_name, mime) or is_svg(display, mime):
            return await asyncio.to_thread(_svg_response, path, bool(thumb))
        # Downscaled thumbnail for image previews — generated once and cached.
        if thumb and mime.startswith("image/"):
            def _thumbnail() -> str:
                thumb_dir = os.path.join(_upload_root(), ".thumbs")
                os.makedirs(thumb_dir, exist_ok=True)
                thumb_path = os.path.join(thumb_dir, file_id + ".jpg")
                if (not os.path.exists(thumb_path)
                        or os.path.getmtime(thumb_path) < os.path.getmtime(path)):
                    with _making_thumbnails:
                        _write_thumbnail(path, thumb_path)
                return thumb_path

            try:
                thumb_path = await asyncio.to_thread(_thumbnail)
                return FileResponse(thumb_path, media_type="image/jpeg", headers=UPLOAD_RESPONSE_HEADERS)
            except Exception as e:
                logger.warning(f"Thumbnail generation failed for {file_id}: {e}")
                # Fall through to the full image.
        # `B232`. The verdict the composer and the attachment opener used to
        # answer with an extension regex, published on the response that already
        # carries the bytes they were going to read anyway — so opening an
        # attachment as a document costs one request, not two, and the browser
        # never re-derives a decision this module has already made. Only on the
        # full download: a thumbnail is an image by construction and the probe
        # would be a read for nothing.
        #
        # `P21-03`. The file comes back under the name it was given —
        # `Q3 Board Pack – final (v2).pdf`, not `Q3_Board_Pack_final_v2.pdf` —
        # and still as `attachment` (`FORBIDDEN.md` Part 2): the header is built
        # by `attachment_disposition`, which has no way to say `inline`.
        # `filename=` is still passed so the response says what it is serving;
        # Starlette only `setdefault`s its own header, so this one is the one sent.
        return FileResponse(
            path,
            media_type=_inert_type(mime),
            filename=display,
            headers={**UPLOAD_RESPONSE_HEADERS,
                     "Content-Disposition": attachment_disposition(display),
                     # `B404`: the row's recorded kind; a row from before
                     # it was recorded is probed, as every row was.
                     UPLOAD_KIND_HEADER: upload_kind(info, path, original_name)},
        )

    # `B1155` (f-import: the chat's HEAD for an upload's kind always got 405).
    # `chat.js` `_uploadKind` asks `HEAD /api/upload/{id}` for `X-Upload-Kind`,
    # and its comment said Starlette adds HEAD to a GET route. FastAPI's
    # `APIRoute` does not (FastAPI 0.141.1): measured `405`, `Allow: GET`, so
    # every *open as document* fell back to the name-only half and the server's
    # verdict on the bytes never arrived. Registered here, as its own route, so
    # the answer is the GET handler's own — one owner check, one
    # `Content-Disposition: attachment`, one nosniff, one kind probe — and the
    # OpenAPI document keeps one operation id per method (`api_route` with both
    # methods gives the two the same id and FastAPI warns). `FileResponse` sends
    # the headers and no body when the method is HEAD.
    @router.head("/{file_id}")
    async def download_file_head(request: Request, file_id: str, thumb: int = 0):
        """The headers `GET /api/upload/{file_id}` would answer with, no body."""
        return await download_file(request, file_id, thumb)

    def _load_upload_info(file_id: str):
        """Look up the uploads.json record for a file_id, with owner/auth checks."""
        # Corruption-tolerant load (see download_file): a bad uploads.json yields
        # {} rather than raising JSONDecodeError out of the vision path.
        db = upload_handler._load_upload_index()
        return next((fi for fi in db.values() if fi.get("id") == file_id), None)

    def _vision_cache_path(file_id: str) -> str:
        cache_dir = os.path.join(_upload_root(), ".vision")
        os.makedirs(cache_dir, exist_ok=True)
        return os.path.join(cache_dir, file_id + ".txt")

    # The empty answer, worded for the person who pressed the button. It is
    # bracketed because that is this product's marker for "not a caption" —
    # `src/chat_handler.py` already declines to fold a cached line starting with
    # `[` into the prompt, so a diagram with no words cannot arrive at the model
    # dressed as a description of itself.
    SVG_NO_TEXT_CAPTION = (
        "[This SVG contains no text. Its source is sent to the model with the "
        "message, so you can ask about the drawing directly.]"
    )

    def _svg_caption_response(path: str, file_id: str, info: dict | None,
                              owner: str | None, cache_path: str):
        """Caption an SVG from the SVG (`B163`), with no model and no network.

        `Law 16` is the first reason and accuracy is the second: `<title>` and
        `<desc>` are the accessible name and description the SVG format defines
        for exactly this, and `<text>` runs are the labels on the drawing, so
        this is the caption the author wrote rather than a guess about pixels
        that were never rendered.

        A file with no text is not cached: the cache doubles as the store for a
        hand-edited caption (`PUT /{id}/vision`), and writing a placeholder into
        it would make the next `GET` serve the placeholder as though a person
        had typed it.
        """
        try:
            with open(path, "rb") as fh:
                content = fh.read(MAX_PREVIEW_SVG_BYTES)
        except OSError as e:
            logger.warning(f"SVG caption read failed for {file_id}: {e}")
            content = b""
        text = svg_caption_text(content)
        if not text:
            return {"text": SVG_NO_TEXT_CAPTION, "cached": False, "source": "svg"}
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception as e:
            logger.warning(f"Vision cache write failed for {file_id}: {e}")
        _sync_gallery_caption_for_upload(info, owner, text)
        return {"text": text, "cached": False, "source": "svg"}

    def _sync_gallery_caption_for_upload(info: dict | None, owner: str | None, text: str) -> None:
        """Copy upload OCR/vision text onto the promoted gallery image row."""
        if not info:
            return
        file_hash = info.get("hash")
        if not file_hash:
            return
        db = SessionLocal()
        try:
            q = db.query(GalleryImage).filter(
                GalleryImage.file_hash == file_hash,
                GalleryImage.is_active == True,  # noqa: E712
            )
            if owner:
                q = q.filter(GalleryImage.owner == owner)
            img = q.first()
            if not img:
                return
            img.caption = (text or "").strip()
            db.commit()
        except Exception as e:
            db.rollback()
            logger.warning("Failed to sync OCR caption to gallery image: %s", e)
        finally:
            db.close()

    @router.get("/{file_id}/vision")
    async def get_vision_text(request: Request, file_id: str, force: int = 0):
        """Return the OCR/description for an uploaded image.

        Cached under UPLOAD_DIR/.vision/{file_id}.txt — first call computes,
        subsequent loads are instant. Pass force=1 to recompute.

        `B163`: an SVG is answered from its own markup and never reaches the
        vision model. The gate was `mime.startswith("image/")`, which
        `image/svg+xml` satisfies, so pressing Caption on a diagram base64'd its
        XML and posted it to a VL endpoint **labelled `data:image/jpeg`** —
        `analyze_image_with_vl_result`'s `mime_map` has no `.svg` and falls back
        to jpeg. An outbound call that cannot succeed (`Law 16`), on the one
        upload type this product has already decided is markup rather than
        pixels (`B103`, `src/svg_runtime.py`).

        **Not `upload_handler.is_image_file`, which is what the row proposed.**
        Measured: that register is `{.png .jpg .jpeg .webp .gif}`, while
        `static/js/chatRenderer.js` draws — and offers this button for —
        `.bmp` as well, and the route accepts every `image/*` MIME, so `.bmp`,
        `.tiff`, `.avif` and `.heic` reach the model today. Swapping the MIME
        prefix for that register would have taken the Caption button away from
        four working formats to fix one broken one (`Law 1`). The question that
        actually separates them is not "is it an image" but "is it markup", and
        `svg_runtime.is_svg` is the gate this product already asks that with.
        """
        if not upload_handler.validate_upload_id(file_id):
            raise HTTPException(400, "Invalid file ID")
        info = _load_upload_info(file_id)
        auth_mgr = getattr(request.app.state, "auth_manager", None)
        auth_configured = bool(auth_mgr and auth_mgr.is_configured)
        current_user = effective_user(request)
        file_owner = info.get("owner") if info else None
        _token_upload_gate(request, file_owner, write=False)   # `B1820`
        if auth_configured:
            if not current_user:
                raise HTTPException(403, "Access denied")
            if file_owner != current_user and not auth_mgr.is_admin(current_user):
                raise HTTPException(404, "File not found")
        path = _resolve_upload_path(file_id, info)
        import mimetypes as _mt
        display_name = (info or {}).get("name") or os.path.basename(path)
        mime = (info or {}).get("mime") or _mt.guess_type(path)[0] or ""
        markup = is_svg(display_name, mime)
        if not markup and not mime.startswith("image/"):
            raise HTTPException(400, "Not an image")
        cache_path = _vision_cache_path(file_id)
        if not force and os.path.exists(cache_path):
            try:
                with open(cache_path, encoding="utf-8") as f:
                    cached_text = f.read()
                _sync_gallery_caption_for_upload(info, file_owner or current_user, cached_text)
                return {"text": cached_text, "cached": True,
                        "source": "svg" if markup else "vision"}
            except Exception as e:
                logger.warning(f"Vision cache read failed for {file_id}: {e}")
        if markup:
            return await asyncio.to_thread(_svg_caption_response, path, file_id, info,
                                           file_owner or current_user, cache_path)
        from src.document_processor import analyze_image_with_vl
        try:
            # `B1588`. A synchronous model call — the endpoint table read, then
            # the request to the vision model — and it ran on the event loop,
            # so every other request waited for the picture to be described.
            text = await asyncio.to_thread(analyze_image_with_vl, path, owner=current_user) or ""
        except Exception as e:
            logger.error(f"Vision analysis failed for {file_id}: {e}")
            raise HTTPException(500, f"Vision analysis failed: {e}")
        try:
            with open(cache_path, "w", encoding="utf-8") as f:
                f.write(text)
        except Exception as e:
            logger.warning(f"Vision cache write failed for {file_id}: {e}")
        _sync_gallery_caption_for_upload(info, file_owner or current_user, text)
        return {"text": text, "cached": False, "source": "vision"}

    @router.put("/{file_id}/vision")
    async def put_vision_text(request: Request, file_id: str):
        """Persist a user-edited vision/OCR text for an attachment. Stored in
        the same cache file so the chat send picks it up as the override."""
        if not upload_handler.validate_upload_id(file_id):
            raise HTTPException(400, "Invalid file ID")
        info = _load_upload_info(file_id)
        if not info:
            raise HTTPException(404, "File not found")
        auth_mgr = getattr(request.app.state, "auth_manager", None)
        auth_configured = bool(auth_mgr and auth_mgr.is_configured)
        current_user = effective_user(request)
        file_owner = info.get("owner")
        _token_upload_gate(request, file_owner, write=True)   # `B1820`
        if auth_configured:
            if not current_user:
                raise HTTPException(403, "Access denied")
            if file_owner != current_user and not auth_mgr.is_admin(current_user):
                raise HTTPException(404, "File not found")
        _resolve_upload_path(file_id, info)
        try:
            body = await request.json()
        except json.JSONDecodeError:
            raise HTTPException(400, "Request body must be valid JSON")
        text = (body or {}).get("text", "")
        if not isinstance(text, str):
            raise HTTPException(400, "text must be a string")
        with open(_vision_cache_path(file_id), "w", encoding="utf-8") as f:
            f.write(text)
        _sync_gallery_caption_for_upload(info, file_owner or current_user, text)
        return {"ok": True}

    async def periodic_rate_limit_cleanup():
        """Background task to run cleanup every hour.

        Local-only, so it is not part of the cross-install herd — spread anyway
        (`P15-10`), because "every recurring job" is a rule worth being able to
        check mechanically and an exception that has to be argued each time is
        an exception nobody checks.
        """
        from src.jitter import sleep_jittered
        while True:
            await sleep_jittered(3600)
            upload_handler.cleanup_rate_limits()
    
    return router, periodic_rate_limit_cleanup
