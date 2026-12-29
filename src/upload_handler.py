# SPDX-License-Identifier: AGPL-3.0-or-later
# src/upload_handler.py
import os
import re
import json
import uuid
import time
import hashlib
import mimetypes
import shutil
import tempfile
import threading
from datetime import datetime, timedelta
from typing import Dict, Any, Optional
from fastapi import HTTPException, UploadFile

from src.upload_limits import (
    CHAT_UPLOAD_MAX_BYTES_ENV,
    DEFAULT_MAX_FILES_PER_REQUEST,
    DEFAULT_UPLOAD_BURST_LIMIT,
    DEFAULT_UPLOAD_BURST_WINDOW_SECONDS,
    DEFAULT_UPLOAD_RATE_LIMIT,
    DEFAULT_UPLOAD_RATE_WINDOW_SECONDS,
    UPLOAD_RATE_LIMIT_SETTING,
    UPLOAD_RATE_WINDOW_SETTING,
    format_byte_limit,
    get_chat_upload_max_bytes,
)
# Derived, not copied: `is_document_file` below used to hand-list 34 extensions
# that had to stay in step with three registers in other files. Importing the
# union makes them the same object. The edge is one-way — document_processor
# takes the handler as a parameter and never imports this module — so a cycle
# here would fail loudly at import rather than existing quietly.
from src.document_processor import (
    INGEST_KIND_BINARY,
    INGEST_KIND_DOCUMENT,
    INGEST_KIND_TEXT,
    INGESTIBLE_EXTS,
    ingest_kind,
    upload_display_name,
)
# `P21-03`: the person's name for a file, and the readable name it is stored
# under. One module answers both for every door (`src/file_names.py`).
from src.file_names import create_unique, display_name, stored_name


_UPLOAD_KINDS = frozenset({INGEST_KIND_TEXT, INGEST_KIND_DOCUMENT, INGEST_KIND_BINARY})


def probe_upload_kind(path: str, name: str) -> str:
    """``ingest_kind`` with the I/O failure folded in.

    A probe that cannot open the file answers ``binary`` — the same thing
    ``looks_like_text`` does with an unreadable path — rather than raising into
    a caller whose job is to save or serve bytes. (Was `routes/upload_routes`'
    `_upload_kind`; `B404` moved it here, beside the save that now asks it.)
    """
    try:
        return ingest_kind(path, name)
    except Exception as exc:
        logger.warning("ingest kind probe failed for %s: %s", path, exc)
        return INGEST_KIND_BINARY


def upload_kind(info: Optional[Dict[str, Any]], path: str = "", name: str = "") -> str:
    """`B404`. What an upload is — ``text``, ``document`` or ``binary`` — read
    off its ``uploads.json`` row.

    The verdict's inputs, the name and the bytes, are both in hand at
    `save_upload` and immutable afterwards, so it is recorded there as ``kind``
    beside every other derived fact about an upload (`mime`, `size`, `width`,
    `checksum_sha256`) and travels with the row. A row saved before `B404` has
    no ``kind``: it is answered by the probe, exactly as every row was before
    (recompute on read; no backfill of files already on disk). *path* and
    *name* override the row's own for that probe — the download route probes
    the path it resolved.
    """
    row = info or {}
    kind = row.get("kind")
    if kind in _UPLOAD_KINDS:
        return kind
    return probe_upload_kind(path or row.get("path") or "", name or row.get("name") or "")


def secure_filename(filename: str) -> str:
    """Sanitize a filename (replaces werkzeug.utils.secure_filename)."""
    import unicodedata
    filename = unicodedata.normalize("NFKD", filename)
    filename = filename.encode("ascii", "ignore").decode("ascii")
    # Replace path separators with underscores
    for sep in (os.sep, os.altsep or "", "/", "\\"):
        if sep:
            filename = filename.replace(sep, "_")
    # Keep only safe characters
    filename = re.sub(r"[^\w\s\-.]", "", filename).strip()
    filename = re.sub(r"[\s]+", "_", filename)
    # Don't allow dotfiles
    filename = filename.lstrip(".")
    return filename or "unnamed"
import logging

logger = logging.getLogger(__name__)

UploadIndexFileSignature = tuple[
    str,
    Optional[int],
    Optional[int],
    Optional[int],
    Optional[int],
    Optional[int],
]
UploadIndexSignature = tuple[UploadIndexFileSignature, ...]


class UploadCleanupSafetyError(RuntimeError):
    """Raised when cleanup cannot prove that destructive work is safe."""

# The extension is optional: save_upload builds the id as `{uuid.hex}{ext}`,
# and a file with no extension (Dockerfile, README, ...) yields a bare 32-hex
# id. Requiring `.ext` made those ids fail validation, so the stored file
# could never be resolved or downloaded again.
UPLOAD_ID_RE = re.compile(r"^[0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?$")
UPLOAD_ID_TOKEN_RE = re.compile(
    r"(?<![0-9a-fA-F])([0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?)(?![A-Za-z0-9])"
)
INTERNAL_UPLOAD_URL_RE = re.compile(
    r"(?:pantheon://attachment/|/api/upload/)"
    r"([0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?)"
    r"(?=$|[\s\"'<>\[\](){},;!?:&#]|\.(?![A-Za-z0-9]))"
)
# `B1915`. `<!--\s*pdf(?:_form)?_source\b[^>]*\bupload_id=["'](id)["'][^>]*-->`
# and `\[Attachment:[^\]\r\n]*\|\s*id=(id)(?:\s*\||\s*\])` are matched by the
# forward-only scanners below. As single regexes, every opener in a run with no
# closing `>` / `]` rescanned to the end of that run: O(n^2), so one chat
# message of openers held the whole process for minutes. The scanners return
# the ids those regexes returned, which the owner check on upload references
# reads (upstream Odysseus 3d91ad82).
_PDF_SOURCE_OPEN_RE = re.compile(r"<!--\s*pdf(?:_form)?_source\b", re.IGNORECASE)
_PDF_SOURCE_ID_RE = re.compile(
    r"\bupload_id=[\"']([0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?)[\"']",
    re.IGNORECASE,
)
_ATTACHMENT_REFERENCE_OPEN_RE = re.compile(r"\[Attachment:", re.IGNORECASE)
_ATTACHMENT_REFERENCE_STOP_RE = re.compile(r"[\]\r\n]")
_ATTACHMENT_REFERENCE_TAIL_RE = re.compile(
    r"\|\s*id=([0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?)(?:\s*\||\s*\])",
    re.IGNORECASE,
)


def _pdf_source_upload_ids(value: str) -> list[str]:
    """IDs from `<!-- pdf_source ... upload_id="<id>" ... -->` comments.

    Every opener before the next `>` shares that `>`: the comment matches only
    if `--` sits right before it, and then with the last `upload_id=` (the
    greedy `[^>]*` backtracks from the right). Otherwise all of those openers
    fail together, so the scan resumes after the `>`.
    """
    found: list[str] = []
    pos = 0
    while True:
        opener = _PDF_SOURCE_OPEN_RE.search(value, pos)
        if opener is None:
            return found
        close = value.find(">", opener.end())
        if close < 0:
            return found
        if value[close - 2:close] == "--":
            last = None
            for last in _PDF_SOURCE_ID_RE.finditer(value, opener.end(), close):
                pass
            if last is not None:
                found.append(last.group(1))
        pos = close + 1


def _attachment_reference_ids(value: str) -> list[str]:
    """IDs from `[Attachment: name | id=<id> | ...]` reference lines.

    The label scan stops at the first `]`/CR/LF, so every opener before that
    stop shares it and can only use the last `|` (scanning right to left)
    whose tail matches. If none does, all of those openers fail together and
    the scan resumes at the stop.
    """
    found: list[str] = []
    pos = 0
    while True:
        opener = _ATTACHMENT_REFERENCE_OPEN_RE.search(value, pos)
        if opener is None:
            return found
        stop = _ATTACHMENT_REFERENCE_STOP_RE.search(value, opener.end())
        end = stop.start() if stop else len(value)
        tail = None
        pipe = value.rfind("|", opener.end(), end)
        while pipe >= 0:
            tail = _ATTACHMENT_REFERENCE_TAIL_RE.match(value, pipe)
            if tail is not None:
                break
            pipe = value.rfind("|", opener.end(), pipe)
        if tail is None:
            pos = end
        else:
            found.append(tail.group(1))
            pos = tail.end()


def is_valid_upload_id(upload_id: str) -> bool:
    """Return True when *upload_id* matches the canonical uploads.json id format."""
    return UPLOAD_ID_RE.fullmatch(upload_id or "") is not None


def upload_path_matches_id(path: Any, upload_id: str) -> bool:
    """Does the stored *path* belong to *upload_id* by where it is on disk?

    `P21-03`. Two layouts, both bound to the id by the path itself rather than
    by the index alone:

    * ``YYYY/MM/DD/<id>`` — every upload before `P21-03`, named by its id;
    * ``YYYY/MM/DD/<id>/<the person's own name>`` — every upload since: the id
      is still the key (URLs, saved references, the cleanup scan), and the
      file inside it carries the name it was given.

    The second layout is why the name is not the key: a directory named for
    the id keeps "this file is that upload" a fact of the filesystem, so the
    walk in ``_find_upload_path`` can never bind an id to a different person's
    ``report.pdf`` that happens to share a name.
    """
    if not isinstance(path, str) or not path or not is_valid_upload_id(upload_id):
        return False
    return (
        os.path.basename(path) == upload_id
        or os.path.basename(os.path.dirname(path)) == upload_id
    )


def extract_upload_ids(value: Any) -> set[str]:
    """Return canonical upload IDs embedded in a persisted URL/text value."""
    if not isinstance(value, str) or not value:
        return set()
    return set(UPLOAD_ID_TOKEN_RE.findall(value))


def extract_internal_upload_ids(value: Any) -> set[str]:
    """Return IDs from explicit internal upload references only.

    Cleanup intentionally uses :func:`extract_upload_ids` conservatively, but
    write-time reservation must not treat an arbitrary 32-hex checksum in note
    or calendar text as an upload reference. Nested JSON-like values are
    supported because note checklist items are persisted as structured data.
    """
    if isinstance(value, dict):
        found: set[str] = set()
        for nested in value.values():
            found.update(extract_internal_upload_ids(nested))
        return found
    if isinstance(value, (list, tuple, set)):
        found: set[str] = set()
        for nested in value:
            found.update(extract_internal_upload_ids(nested))
        return found
    if not isinstance(value, str) or not value:
        return set()
    return (
        set(INTERNAL_UPLOAD_URL_RE.findall(value))
        | set(_pdf_source_upload_ids(value))
        | set(_attachment_reference_ids(value))
    )


def reserve_upload_references(
    upload_handler: Any,
    owner: Optional[str],
    *values: Any,
) -> Optional[str]:
    """Reserve upload IDs in values before a caller persists references.

    Returns the first ID that cannot be owner-checked/reserved, otherwise
    ``None``. A missing handler is treated as no-op for backward-compatible
    route factories; production wires the shared UploadHandler instance.
    """
    if upload_handler is None:
        return None
    upload_ids: set[str] = set()
    for value in values:
        upload_ids.update(extract_internal_upload_ids(value))
    return reserve_upload_ids(upload_handler, owner, upload_ids)


def reserve_upload_ids(
    upload_handler: Any,
    owner: Optional[str],
    upload_ids: Any,
) -> Optional[str]:
    """Owner-reserve canonical IDs from a trusted structured reference field."""
    if upload_handler is None:
        return None
    canonical_ids = {
        str(upload_id).strip()
        for upload_id in (upload_ids or [])
        if is_valid_upload_id(str(upload_id).strip())
    }
    for upload_id in sorted(canonical_ids):
        try:
            resolved = upload_handler.reserve_upload(
                upload_id,
                owner=owner,
                allow_admin=False,
            )
        except Exception:
            resolved = None
        if not resolved:
            return upload_id
    return None


def reserve_message_upload_references(
    upload_handler: Any,
    owner: Optional[str],
    content: Any,
    metadata: Any = None,
) -> Optional[str]:
    """Reserve explicit chat references, including structured attachment IDs."""
    upload_ids = extract_internal_upload_ids(content)
    if metadata not in (None, ""):
        if isinstance(metadata, str):
            metadata = json.loads(metadata)
        if not isinstance(metadata, dict):
            raise ValueError("message metadata must be a JSON object")
        upload_ids.update(extract_internal_upload_ids(metadata))
        from src.attachment_refs import attachment_refs_from_metadata

        upload_ids.update(
            str(ref.get("attachment_id") or "").strip()
            for ref in attachment_refs_from_metadata(metadata)
            if ref.get("attachment_id")
        )
    return reserve_upload_ids(upload_handler, owner, upload_ids)


def _build_upload_id(safe_filename: str) -> str:
    """Build a unique upload id whose extension matches UPLOAD_ID_RE.

    secure_filename keeps '_' and '-', so an extension like '.jpg-1' (the
    suffix browsers append to duplicate downloads) or '.v1_final' produced an
    id that failed is_valid_upload_id, making the saved file permanently
    unreadable (every read path gates on validate_upload_id). Sanitize the
    extension to the single-alnum shape the id contract requires.
    """
    _, ext = os.path.splitext(safe_filename or "")
    ext = re.sub(r"[^A-Za-z0-9]", "", ext)
    return uuid.uuid4().hex + (("." + ext) if ext else "")


def count_recent_uploads(
    timestamps,
    now: float,
    window: float = DEFAULT_UPLOAD_BURST_WINDOW_SECONDS,
) -> int:
    """Number of upload events in *timestamps* within the last *window* seconds.

    Used by the per-IP burst gate. The count is of genuine prior upload
    events — it must NOT scale with how many files are in the *current* request,
    or a single multi-file batch would reject itself (issue #1346).

    `P12-06`. This counts **completed** uploads, not uploads in flight: every
    timestamp is appended by `save_upload` when a file is accepted and nothing
    removes one when the upload finishes. It was called a concurrency guard for
    exactly as long as nobody read it. The default window is a named constant
    now because the caller passes an operator-settable one."""
    if not timestamps:
        return 0
    cutoff = now - window
    return sum(1 for t in timestamps if t > cutoff)


# Server-side cap on how many files one POST /api/upload request may carry.
# The browser has its own cap (MAX_FILES in static/js/fileHandler.js) but that is
# advisory: the route accepted an unbounded list, so the only real ceilings were
# starlette's form parser (max_files=1000) and UploadHandler.upload_rate_limit
# below — and the rate limit only fires part-way through a batch, after earlier
# files are already on disk.
#
# The value has to sit inside a window, and tests/test_upload_multifile.py pins
# both ends:
#   >= the browser's MAX_FILES         or a legitimate full batch gets a 400
#   <= UploadHandler.upload_rate_limit or the tail of an accepted batch 429s
# The browser cap is 10 today and 25 is the ceiling P2-11 plans for it, so the
# server cap is set at 25 and the frontend can be raised to it without a
# coordinated server change. Raising MAX_FILES past 25 fails the pinning test.
# `P12-02`. The number now lives in `src/upload_limits.py` beside the resolver
# that layers a role profile and an instance setting over it, and this name is
# that number rather than a second copy of 25 (`Law 7`). Everything the comment
# above says still holds: it is the BUILT-IN DEFAULT and the bottom of four
# layers, and `tests/test_upload_multifile.py` still pins it inside the window.
MAX_FILES_PER_REQUEST = DEFAULT_MAX_FILES_PER_REQUEST


def shown_size(picture) -> tuple:
    """The width and height an opened picture is shown at. No pixel is decoded
    for it: a small file can hold some 700 MB of them. Pillow's own reading of a
    PNG's tags opens them all when it has no tag ahead of its pixels, so the
    reading all formats share is asked instead."""
    from PIL import Image
    if picture.format == "TIFF":
        return picture.size     # Pillow has turned this one already
    turned = Image.Image.getexif(picture).get(0x0112) in (5, 6, 7, 8)   # these lie on their side
    return picture.size[::-1] if turned else picture.size


class UploadHandler:
    def __init__(self, base_dir: str, upload_dir: str):
        self.base_dir = base_dir
        self.upload_dir = upload_dir
        self.max_upload_size = get_chat_upload_max_bytes()
        # `P12-06`. Was `self.max_concurrent_uploads = 3`. Both halves of that
        # line were wrong: the number could only be changed by rebuilding, and
        # "concurrent" described a ten-second lookback over finished uploads.
        # The old name survives as a property below (`Law 1`) and is an alias
        # for this attribute, not a second copy of it (`Law 7`).
        self.upload_burst_limit = DEFAULT_UPLOAD_BURST_LIMIT
        self.upload_burst_window_seconds = DEFAULT_UPLOAD_BURST_WINDOW_SECONDS
        self.cleanup_days = 30
        # Per-IP per-minute cap. save_upload() counts EACH file, and the chat
        # composer lets a user attach up to MAX_FILES (10, static/js/fileHandler.js)
        # in one batch — so this must comfortably exceed 10, or a single 6+ file
        # attach is rejected mid-batch (issue #1346: "5 work, 6 fail"). Burst abuse
        # is separately bounded by max_concurrent_uploads. Headroom for a few full
        # batches per minute.
        # `B2514`: the two `60`s live in `src/upload_limits.py` now, where the
        # Limits card reads the same bottom layer this handler starts from.
        self.upload_rate_limit = DEFAULT_UPLOAD_RATE_LIMIT  # 60 file-uploads per window per IP
        self.upload_rate_window = DEFAULT_UPLOAD_RATE_WINDOW_SECONDS  # 60 seconds
        
        # Track upload rates
        self.upload_rate_log: Dict[str, list] = {}
        self._upload_rate_lock = threading.Lock()
        self._upload_rate_counter = 0
        self._upload_rate_max_entries = 1000
        # Serialise the read-modify-write of uploads.json within one
        # Python process. Scope: single FastAPI worker (the default
        # uvicorn deployment). Cross-process / multi-worker deployments
        # need an additional file-level lock (flock) or a database;
        # the atomic-rename write below keeps on-disk state consistent
        # on its own but does not serialise writers across processes.
        self._index_lock = threading.Lock()
        
        # Create upload directory
        os.makedirs(self.upload_dir, exist_ok=True)
        
        # Initialize file detector
        try:
            import magic
            self.file_detector = magic.Magic(mime=True)
        except Exception:
            self.file_detector = None
            logger.warning("python-magic not available, falling back to basic detection")

        # In-memory index cache to avoid O(N) disk I/O on every request
        self._index_cache: Optional[Dict[str, Any]] = None
        self._index_signature: Optional[UploadIndexSignature] = None
    
    # ── The live limits (`P12-01`, `P12-03`, `P12-05b`) ────────────────────
    #
    # The three attributes set in `__init__` above are the BOTTOM layer, not
    # the answer. Each helper resolves
    # **role profile -> instance setting -> env -> the attribute**, per
    # request, so an operator can change a cap or a throttle from the settings
    # store and the next upload honours it without a restart.
    #
    # Reading the attribute as the floor rather than closing over a number is
    # `Law 1` and it is also what keeps six existing tests honest: they set
    # `handler.upload_rate_limit = 100` or `handler.max_upload_size` directly,
    # and that keeps deciding whenever nothing above it is configured.

    def effective_max_upload_size(self, owner: str | None = None) -> int:
        """The chat composer's per-file byte cap, resolved now."""
        from src.upload_limits import resolve_byte_cap
        try:
            return resolve_byte_cap(
                "chat_upload_max_bytes", CHAT_UPLOAD_MAX_BYTES_ENV,
                self.max_upload_size, owner,
            )[0]
        except ValueError:
            # A malformed environment value already stopped `__init__`, so this
            # cannot fire on a running process. It is here because a cap that
            # raises mid-upload is a worse failure than one that is stale.
            return self.max_upload_size

    def effective_upload_rate_limit(self, owner: str | None = None) -> int:
        """Uploads per window per IP, resolved now (`P12-05b`).

        SETTINGS-ONLY — there is no `PANTHEON_UPLOAD_RATE_LIMIT`, and the
        omission is deliberate: none existed before this row, so `Law 1`
        requires nothing, and a new variable would be a second place the same
        number can be set (`Law 13`).

        `minimum=1`. There is no value meaning *off*: `FORBIDDEN.md` Part 2
        keeps the throttles, and making the number policy is a different act
        from removing the limiter.
        """
        # `B2514`: through the one resolver the Limits card also asks, with
        # `LIMIT_RANGES`' bounds — (1, 100,000), the numbers this call spelled.
        from src.upload_limits import resolve_upload_rate_detail
        return resolve_upload_rate_detail(
            UPLOAD_RATE_LIMIT_SETTING, owner, fallback=self.upload_rate_limit)[0]

    def effective_upload_rate_window(self, owner: str | None = None) -> int:
        """The window those uploads are counted over, in seconds."""
        from src.upload_limits import resolve_upload_rate_detail
        return resolve_upload_rate_detail(
            UPLOAD_RATE_WINDOW_SETTING, owner, fallback=self.upload_rate_window)[0]

    @property
    def max_concurrent_uploads(self) -> int:
        """The old name for `upload_burst_limit` (`P12-06`).

        `Law 1` — the name does not vanish because it turned out to be wrong.
        It is a property rather than a second attribute so the two cannot
        drift: a parallel integer would be a fork in the maintenance path where
        one side goes stale (`Law 7`).

        Who still spells it this way, measured 2026-09-18 over tracked `.py`:
        `tests/test_upload_multifile.py`'s `_fake_handler` sets it on its stand-in,
        `SecurityConfig` in `src/config.py` declares an unread copy of it (`B562`), and
        `routes/upload_routes.py` reads it as the fallback for a handler that
        predates the rename. One of those three is a real caller and the gate
        still has to work for it.

        The name is kept and not trusted: nothing in this class or in
        `routes/upload_routes.py` counts uploads in flight, and the rejection
        the route raises no longer says "concurrent".
        """
        return self.upload_burst_limit

    @max_concurrent_uploads.setter
    def max_concurrent_uploads(self, value: int) -> None:
        self.upload_burst_limit = value

    def inside_base_dir(self, path: str) -> bool:
        """Check if path is inside base directory"""
        base = os.path.realpath(self.base_dir)
        p = os.path.realpath(path)
        try:
            return os.path.commonpath([base, p]) == base
        except Exception:
            return False
    
    def get_upload_dir(self):
        """Get date-based upload directory"""
        now = datetime.now()
        upload_dir = os.path.join(self.upload_dir, now.strftime("%Y"), now.strftime("%m"), now.strftime("%d"))
        os.makedirs(upload_dir, exist_ok=True)
        return upload_dir
    
    def calculate_file_hash(self, file_obj) -> str:
        """Calculate SHA-256 hash of file content."""
        file_obj.seek(0)
        hash_sha256 = hashlib.sha256()
        for chunk in iter(lambda: file_obj.read(4096), b""):
            hash_sha256.update(chunk)
        file_obj.seek(0)
        return hash_sha256.hexdigest()
    
    def detect_content_type(self, file_obj, original_filename: str) -> str:
        """Detect MIME type based on file content, with extension fallback."""
        content_type = "application/octet-stream"
        if self.file_detector:
            try:
                file_obj.seek(0)
                content_type = self.file_detector.from_buffer(file_obj.read(1024))
                file_obj.seek(0)
            except Exception as e:
                logger.warning(f"Failed to detect content type: {e}")
        
        if not content_type or content_type == "application/octet-stream":
            _, ext = os.path.splitext(original_filename.lower())
            if ext:
                content_type = mimetypes.guess_type(original_filename)[0] or content_type
        
        return content_type
        
    def is_image_file(self, filename: str, content_type: str = None) -> bool:
        """Check if a file is an image based on extension or content type."""
        image_extensions = {'.png', '.jpg', '.jpeg', '.webp', '.gif'}
        image_mime_types = {
            'image/png', 'image/jpeg', 'image/jpg', 'image/webp', 'image/gif'
        }
        
        # Check by extension
        _, ext = os.path.splitext(filename.lower())
        if ext in image_extensions:
            return True
            
        # Check by content type if provided
        if content_type and content_type in image_mime_types:
            return True
            
        return False
        
    def is_document_file(self, filename: str, content_type: str = None) -> bool:
        """Check if a file is a document based on extension or content type.

        The extension half is `INGESTIBLE_EXTS` itself, not a copy of it. What
        this call means is "chat ingest has an extractor for this file", and the
        extractors are the three registers that set is built from, so accepting
        an extension none of them handles is never right: the upload succeeds,
        the chip renders, and `build_user_content` emits a banner instead of the
        file. The hand-written list this replaces was exactly equal to the union
        when measured — the point is that it can no longer stop being.
        """
        document_mime_types = {
            'application/pdf', 
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document',
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            'application/vnd.openxmlformats-officedocument.presentationml.presentation',
            'application/vnd.ms-excel',
            'application/epub+zip',
            'text/plain'
        }
        
        # Check by extension
        _, ext = os.path.splitext(filename.lower())
        if ext in INGESTIBLE_EXTS:
            return True
            
        # Check by content type if provided
        if content_type and content_type in document_mime_types:
            return True
            
        return False
            
    def is_audio_file(self, filename: str, content_type: str = None) -> bool:
        """Check if a file is an audio file based on extension or content type."""
        audio_extensions = {'.webm', '.wav', '.mp3', '.m4a', '.ogg'}
        audio_mime_types = {
            'audio/webm', 'audio/wav', 'audio/mpeg', 'audio/mp4', 'audio/ogg'
        }
        
        # Check by extension
        _, ext = os.path.splitext(filename.lower())
        if ext in audio_extensions:
            return True
            
        # Check by content type if provided
        if content_type and content_type in audio_mime_types:
            return True
            
        return False
    
    @staticmethod
    def _parse_upload_timestamp(value: Any) -> Optional[datetime]:
        if not isinstance(value, str) or not value.strip():
            return None
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone().replace(tzinfo=None)
            return parsed
        except (TypeError, ValueError):
            return None

    @classmethod
    def _upload_metadata_is_recent(cls, info: Dict[str, Any], cutoff_date: datetime) -> bool:
        """Return True when upload metadata records activity inside retention."""
        for field in ("last_accessed", "created_at", "uploaded_at"):
            parsed = cls._parse_upload_timestamp(info.get(field))
            if parsed is None:
                continue
            if parsed >= cutoff_date:
                return True
        return False

    @classmethod
    def _upload_index_keys_for_file(
        cls,
        upload_index: Dict[str, Any],
        upload_id: str,
        file_path: str,
    ) -> list[str]:
        """Find a coherent set of index rows for one physical upload.

        Every related row must agree on ID, canonical path, owner, and a
        non-empty checksum. Each row must also contain the complete lifecycle
        timestamps written for new uploads. Ambiguous or incomplete index
        state cannot authorize destructive cleanup.
        """
        target_path = os.path.normcase(os.path.realpath(file_path))
        matches: list[str] = []
        owners: set[str] = set()
        checksums: set[str] = set()
        for key, info in upload_index.items():
            if not isinstance(info, dict):
                continue
            stored_path = info.get("path")
            stored_real_path = (
                os.path.normcase(os.path.realpath(stored_path))
                if isinstance(stored_path, str) and stored_path
                else None
            )
            same_id = info.get("id") == upload_id
            same_path = stored_real_path == target_path
            if not same_id and not same_path:
                continue
            if not same_id or not same_path:
                logger.warning(
                    "Skipping ambiguous cleanup candidate %s: related row has id=%r path=%r",
                    file_path,
                    info.get("id"),
                    stored_path,
                )
                return []

            owner = info.get("owner")
            if not isinstance(owner, str) or not owner.strip():
                logger.warning(
                    "Skipping incomplete cleanup candidate %s: matching row has no owner",
                    file_path,
                )
                return []

            row_checksums = {
                str(info.get(field)).strip().lower()
                for field in ("hash", "checksum_sha256")
                if info.get(field) is not None and str(info.get(field)).strip()
            }
            if not row_checksums:
                logger.warning(
                    "Skipping incomplete cleanup candidate %s: matching row has no checksum",
                    file_path,
                )
                return []
            if len(row_checksums) != 1:
                logger.warning(
                    "Skipping ambiguous cleanup candidate %s: matching row has conflicting checksums",
                    file_path,
                )
                return []

            lifecycle_fields = ("uploaded_at", "created_at", "last_accessed")
            if any(
                cls._parse_upload_timestamp(info.get(field)) is None
                for field in lifecycle_fields
            ):
                logger.warning(
                    "Skipping incomplete cleanup candidate %s: matching row lacks lifecycle timestamps",
                    file_path,
                )
                return []

            matches.append(key)
            owners.add(owner)
            checksums.update(row_checksums)

        if len(owners) > 1 or len(checksums) > 1:
            logger.warning(
                "Skipping ambiguous cleanup candidate %s: matching rows disagree on owner or checksum",
                file_path,
            )
            return []
        return matches

    def cleanup_old_uploads(
        self,
        referenced_upload_ids: Optional[set[str]] = None,
        referenced_upload_hashes: Optional[set[str]] = None,
    ):
        """Remove expired uploads proven unreferenced by a complete snapshot.

        ``None`` means reference discovery was not completed, so cleanup fails
        closed and removes nothing. The admin route supplies both sets after
        scanning persisted chats, documents, and gallery records.
        """
        if referenced_upload_ids is None or referenced_upload_hashes is None:
            logger.warning("Upload cleanup skipped: persisted reference snapshot unavailable")
            return 0

        try:
            cleanup_started_at = datetime.now()
            cutoff_date = cleanup_started_at - timedelta(days=self.cleanup_days)
            cleaned_count = 0

            referenced_ids = {str(value) for value in referenced_upload_ids}
            referenced_hashes = {str(value) for value in referenced_upload_hashes}
            uploads_db_path = os.path.join(self.upload_dir, "uploads.json")

            # Keep index mutation and file removal serialized with upload writes.
            # Each row removal is atomically persisted before the bytes are
            # deleted; if deletion fails, the previous index is restored.
            with self._index_lock:
                current_index = dict(self._load_upload_index(fail_on_error=True))

                for root, dirs, files in os.walk(self.upload_dir, followlinks=False):
                    is_junction = getattr(os.path, "isjunction", lambda _path: False)
                    dirs[:] = [
                        directory
                        for directory in dirs
                        if not os.path.islink(os.path.join(root, directory))
                        and not is_junction(os.path.join(root, directory))
                    ]
                    if root == self.upload_dir:
                        continue
                    if not self._inside_upload_dir(root):
                        dirs[:] = []
                        continue

                    path_parts = root.split(os.sep)
                    # `P21-03`. An upload since this row is
                    # `YYYY/MM/DD/<id>/<its own name>`: the id is the directory
                    # and the date is one level up. One before it is
                    # `YYYY/MM/DD/<id>`. Either way the id comes from the path,
                    # never from the readable name, so reference discovery is
                    # still asked about ids only.
                    layout_id = (
                        path_parts[-1]
                        if len(path_parts) >= 5 and self.validate_upload_id(path_parts[-1])
                        else None
                    )
                    date_parts = path_parts[-4:-1] if layout_id else path_parts[-3:]
                    if len(path_parts) < 4:
                        continue
                    try:
                        dir_date = datetime(int(date_parts[0]), int(date_parts[1]), int(date_parts[2]))
                    except (ValueError, IndexError):
                        continue
                    if dir_date >= cutoff_date:
                        continue

                    for file in files:
                        # Reference discovery only understands canonical upload
                        # IDs; unknown files fail closed instead of being swept.
                        upload_id = layout_id or file
                        if not self.validate_upload_id(upload_id):
                            continue

                        file_path = os.path.join(root, file)
                        if not self._inside_upload_dir(file_path):
                            logger.warning(
                                "Skipping cleanup candidate outside upload directory: %s",
                                file_path,
                            )
                            continue
                        matching_keys = self._upload_index_keys_for_file(
                            current_index,
                            upload_id,
                            file_path,
                        )
                        matching_rows = [
                            current_index[key]
                            for key in matching_keys
                            if isinstance(current_index.get(key), dict)
                        ]

                        # Files without authoritative live index rows are not
                        # eligible for destructive cleanup. Reference hashes,
                        # recency, and ownership cannot be proven for them.
                        if not matching_rows:
                            continue

                        is_referenced = upload_id in referenced_ids or any(
                            str(info.get("id") or "") in referenced_ids
                            or str(info.get("hash") or "") in referenced_hashes
                            or str(info.get("checksum_sha256") or "") in referenced_hashes
                            for info in matching_rows
                        )
                        metadata_is_recent = any(
                            self._upload_metadata_is_recent(info, cutoff_date)
                            for info in matching_rows
                        )
                        if is_referenced or metadata_is_recent:
                            continue

                        reduced_index = {
                            key: value
                            for key, value in current_index.items()
                            if key not in matching_keys
                        }
                        if matching_keys:
                            try:
                                self._atomic_write_json(
                                    uploads_db_path,
                                    reduced_index,
                                    sync_backup=True,
                                )
                            except Exception as e:
                                try:
                                    self._atomic_write_json(
                                        uploads_db_path,
                                        current_index,
                                        sync_backup=True,
                                    )
                                except Exception:
                                    logger.exception(
                                        "Failed to restore upload indexes after reconciliation failed for %s",
                                        file_path,
                                    )
                                    raise UploadCleanupSafetyError(
                                        "upload index rollback failed before file removal"
                                    ) from e
                                logger.warning(
                                    "Failed to reconcile upload index before removing %s: %s",
                                    file_path,
                                    e,
                                )
                                continue

                        try:
                            os.remove(file_path)
                        except FileNotFoundError:
                            # The bytes are already absent. Keep the reduced
                            # lifecycle index instead of recreating a stale row.
                            current_index = reduced_index
                            logger.info(
                                "Reconciled missing expired upload from index: %s",
                                file_path,
                            )
                            continue
                        except Exception as e:
                            if matching_keys:
                                try:
                                    self._atomic_write_json(
                                        uploads_db_path,
                                        current_index,
                                        sync_backup=True,
                                    )
                                except Exception:
                                    logger.exception(
                                        "Failed to restore upload index after removal failed for %s",
                                        file_path,
                                    )
                                    raise UploadCleanupSafetyError(
                                        "upload index rollback failed after file removal was refused"
                                    ) from e
                            logger.warning(f"Failed to remove {file_path}: {e}")
                            continue

                        current_index = reduced_index
                        cleaned_count += 1
                        logger.info(f"Cleaned up old unreferenced upload: {file_path}")

                    try:
                        if not os.listdir(root):
                            os.rmdir(root)
                            logger.info(f"Removed empty upload directory: {root}")
                    except Exception as e:
                        logger.warning(f"Failed to inspect/remove directory {root}: {e}")

            logger.info(f"Upload cleanup completed: {cleaned_count} files removed")
            return cleaned_count
        except Exception as e:
            logger.error(f"Upload cleanup failed: {e}")
            raise UploadCleanupSafetyError("upload cleanup safety checks failed") from e
    
    def validate_upload_id(self, upload_id: str) -> bool:
        """Validate that the upload ID matches the expected pattern."""
        return is_valid_upload_id(upload_id)

    @staticmethod
    def _same_upload_name(info: Dict[str, Any], display: str, safe_filename: str) -> bool:
        """Is this row the same *name* as the upload being saved? (`B77`, `P21-03`)

        A row written since `P21-03` carries the person's own ``display_name``
        and is compared on it exactly, so `a b.txt` and `a_b.txt` — one ASCII
        form, two names — stay two files and the model is never told the other
        one's name. A row written before it is compared the way it always was,
        through ``secure_filename`` on both sides, so an index from before this
        row still dedups (`Law 1`).
        """
        row_display = info.get("display_name")
        if isinstance(row_display, str) and row_display:
            return row_display == display
        return secure_filename(upload_display_name(info)) == safe_filename

    def _inside_upload_dir(self, path: str) -> bool:
        """Check if path is inside the upload directory."""
        base = os.path.normcase(os.path.realpath(self.upload_dir))
        p = os.path.normcase(os.path.realpath(path))
        try:
            return os.path.commonpath([base, p]) == base
        except Exception:
            return False

    def _atomic_write_json(
        self,
        path: str,
        data: dict,
        *,
        sync_backup: bool = False,
    ) -> None:
        """Write `data` to `path` atomically: write to a temp file in the
        same directory, then `os.replace` onto the target. The kernel
        guarantees `os.replace` is atomic on POSIX, so a reader either
        sees the old contents or the new contents, never a half-written
        file. Normally `.bak` retains the previous good state. Destructive
        lifecycle transitions use ``sync_backup=True`` so recovery cannot
        resurrect metadata for bytes that were deliberately removed.
        """
        directory = os.path.dirname(path) or "."

        def _replace_json(target: str) -> None:
            fd, tmp = tempfile.mkstemp(
                prefix=".uploads-",
                suffix=".tmp",
                dir=directory,
            )
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    json.dump(data, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, target)
            except Exception:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise

        if sync_backup:
            _replace_json(path + ".bak")
        elif os.path.exists(path):
            try:
                shutil.copy2(path, path + ".bak")
            except OSError:
                pass

        _replace_json(path)
        # Update cache if this is the main index
        if path.endswith("uploads.json"):
            self._index_cache = data
            self._index_signature = self._upload_index_signature(
                (path, path + ".bak")
            )

    @staticmethod
    def _upload_index_signature(
        paths: tuple[str, ...],
    ) -> Optional[UploadIndexSignature]:
        """Return file identities strong enough to validate the index cache.

        Modification time alone is insufficient: a torn write can change a
        file without receiving a strictly newer timestamp on some filesystems.
        Size, inode, and nanosecond change times make those mutations visible
        while preserving the cache fast path for unchanged files.
        """
        signature: list[UploadIndexFileSignature] = []
        for candidate in paths:
            try:
                stat_result = os.stat(candidate)
            except FileNotFoundError:
                signature.append((candidate, None, None, None, None, None))
                continue
            except OSError:
                return None
            signature.append(
                (
                    candidate,
                    stat_result.st_dev,
                    stat_result.st_ino,
                    stat_result.st_size,
                    stat_result.st_mtime_ns,
                    stat_result.st_ctime_ns,
                )
            )
        return tuple(signature)

    def _load_upload_index(self, *, fail_on_error: bool = False) -> Dict[str, Any]:
        """Load the upload index from disk/cache. Uses file-identity validation
        to avoid redundant parsing on hot paths without missing same-timestamp
        mutations. When ``fail_on_error`` is true, a missing, malformed, or
        unreadable live index raises so destructive callers cannot mistake
        corruption for an empty store.
        """
        uploads_db_path = os.path.join(self.upload_dir, "uploads.json")
        candidates = (uploads_db_path, uploads_db_path + ".bak")
        for _attempt in range(3):
            signature = self._upload_index_signature(candidates)
            if fail_on_error:
                # A backup is intentionally the previous snapshot. It is useful for
                # non-destructive reads, but cannot authorize deletion when the live
                # index is missing or corrupt.
                if not os.path.exists(uploads_db_path):
                    raise ValueError("live uploads database is missing")
                existing_candidates = [uploads_db_path]
            else:
                existing_candidates = [
                    path for path in candidates if os.path.exists(path)
                ]
            if not existing_candidates:
                self._index_cache = {}
                self._index_signature = signature
                return {}

            # Check cache validity
            if (
                not fail_on_error
                and signature is not None
                and self._index_cache is not None
                and signature == self._index_signature
            ):
                return self._index_cache

            # Try the live file first, fall back to the .bak sibling if the
            # live file is truncated/corrupted. A candidate parsed from an old
            # inode is accepted only when the whole index signature stays
            # stable through the read; otherwise retry so the cache cannot pair
            # stale data with a fresh replacement signature.
            index_changed_during_read = False
            for candidate in existing_candidates:
                try:
                    with open(candidate, "r", encoding="utf-8") as f:
                        data = json.load(f)
                    verified_signature = self._upload_index_signature(candidates)
                    if (
                        signature is not None
                        and verified_signature is not None
                        and verified_signature != signature
                    ):
                        index_changed_during_read = True
                        break
                    if isinstance(data, dict):
                        self._index_cache = data
                        self._index_signature = verified_signature
                        return data
                except Exception as e:
                    logger.warning(f"Failed to read uploads database ({candidate}): {e}")
                    verified_signature = self._upload_index_signature(candidates)
                    if (
                        signature is not None
                        and verified_signature is not None
                        and verified_signature != signature
                    ):
                        index_changed_during_read = True
                        break
                    continue
            if index_changed_during_read:
                continue
            break

        if fail_on_error:
            raise ValueError("live uploads database is unreadable")
        self._index_cache = {}
        self._index_signature = self._upload_index_signature(candidates)
        return {}

    def get_upload_info(self, upload_id: str) -> Optional[Dict[str, Any]]:
        """Return the uploads.json metadata row for an upload ID, if present."""
        if not self.validate_upload_id(upload_id):
            return None
        for info in self._load_upload_index().values():
            if isinstance(info, dict) and info.get("id") == upload_id:
                return dict(info)
        return None

    def display_names_for(self, upload_ids: Any, *, owner: Optional[str]) -> Dict[str, str]:
        """``{upload id: the name it is known by now}`` for those of
        *upload_ids* that are still indexed and that *owner* may read —
        **read-only**, for showing names, never for reading bytes.

        `B1001`. A chat message saved before `P21-03` carries its attachments'
        names as they were then — the ASCII fold, `Q3_Board_Pack_final_v2.pdf`
        — and the history route asks this for the name the upload row gives
        today (`upload_display_name`: the person's own, recovered from
        `original_name` for a row from before). An id missing here keeps what
        was saved: the upload has gone, or is not this owner's.

        Not :meth:`resolve_upload`, which *reserves*: it writes the index (the
        `last_accessed` touch) and checks the file on disk, which is right
        before bytes are read and wrong on every history load. The owner rule
        is :meth:`reserve_upload`'s without the admin widening — a history is
        only ever shown to the person who owns the chat — and ids whose rows
        disagree about their owner answer nothing, as they do there.
        """
        wanted = {str(i) for i in (upload_ids or ()) if i and self.validate_upload_id(str(i))}
        if not wanted:
            return {}
        rows: Dict[str, list] = {}
        for info in self._load_upload_index().values():
            if isinstance(info, dict) and info.get("id") in wanted:
                rows.setdefault(info["id"], []).append(info)
        names: Dict[str, str] = {}
        for upload_id, matching in rows.items():
            owners = {r.get("owner") for r in matching}
            if len(owners) != 1:
                continue
            row_owner = next(iter(owners))
            if owner and row_owner != owner:
                continue
            if not owner and row_owner is not None:
                continue
            # No path fallback: a row that names nothing would answer with its
            # stored file's name — the id — over the name that was saved.
            name = upload_display_name(matching[0])
            if name:
                names[upload_id] = name
        return names

    def reserve_upload(
        self,
        upload_id: str,
        *,
        owner: Optional[str],
        auth_manager: Any = None,
        allow_admin: bool = False,
    ) -> Optional[Dict[str, Any]]:
        """Owner-check and reserve an indexed upload against cleanup.

        The live index lookup, ownership/path validation, and access touch all
        occur under the cleanup lock. A durable-reference writer must not
        commit when this returns ``None``.
        """
        if not self.validate_upload_id(upload_id):
            return None

        auth_configured = bool(auth_manager and getattr(auth_manager, "is_configured", False))
        if auth_configured and not owner:
            return None

        uploads_db_path = os.path.join(self.upload_dir, "uploads.json")
        with self._index_lock:
            try:
                current = dict(self._load_upload_index(fail_on_error=True))
            except Exception:
                logger.warning("Cannot reserve upload %s without a valid live index", upload_id)
                return None
            matching_keys = [
                key
                for key, info in current.items()
                if isinstance(info, dict) and info.get("id") == upload_id
            ]
            if not matching_keys:
                return None

            matching_rows = [dict(current[key]) for key in matching_keys]
            row_owners = {
                str(row.get("owner")) if row.get("owner") is not None else None
                for row in matching_rows
            }
            row_hashes = {
                str(row.get("hash") or row.get("checksum_sha256"))
                for row in matching_rows
                if row.get("hash") or row.get("checksum_sha256")
            }
            if len(row_owners) != 1 or len(row_hashes) > 1:
                logger.warning(
                    "Cannot reserve ambiguous upload index rows for %s",
                    upload_id,
                )
                return None

            is_admin = False
            if allow_admin and owner and auth_manager and hasattr(auth_manager, "is_admin"):
                try:
                    is_admin = bool(auth_manager.is_admin(owner))
                except Exception:
                    is_admin = False

            now = datetime.now()
            current_info = matching_rows[0]
            if owner and not is_admin and current_info.get("owner") != owner:
                return None
            if not owner and current_info.get("owner") is not None:
                return None

            existing_paths: set[str] = set()
            for row in matching_rows:
                stored_path = row.get("path")
                if not stored_path:
                    continue
                if not self._inside_upload_dir(stored_path):
                    logger.warning(
                        "Cannot reserve upload %s with an out-of-root index path",
                        upload_id,
                    )
                    return None
                if os.path.isfile(stored_path):
                    # `P21-03`: bound by its own name (`<id>`) or by its
                    # directory (`<id>/<the person's name>`), never by the index
                    # row alone.
                    if not upload_path_matches_id(stored_path, upload_id):
                        return None
                    existing_paths.add(os.path.normcase(os.path.realpath(stored_path)))
            if len(existing_paths) > 1:
                logger.warning("Cannot reserve upload %s with multiple indexed paths", upload_id)
                return None
            path = next(iter(existing_paths), None) or self._find_upload_path(
                upload_id, stored_name=current_info.get("stored_name"))
            if not path or not os.path.isfile(path) or not self._inside_upload_dir(path):
                return None

            last_accessed = self._parse_upload_timestamp(current_info.get("last_accessed"))
            path_changed = current_info.get("path") != path
            needs_write = (
                path_changed
                or last_accessed is None
                or last_accessed < now - timedelta(minutes=5)
            )
            if needs_write:
                accessed_at = now.isoformat()
                updated_index = dict(current)
                for key in matching_keys:
                    updated = dict(updated_index[key])
                    updated["path"] = path
                    updated["last_accessed"] = accessed_at
                    updated_index[key] = updated
                try:
                    self._atomic_write_json(
                        uploads_db_path,
                        updated_index,
                        sync_backup=True,
                    )
                except Exception:
                    try:
                        self._atomic_write_json(
                            uploads_db_path,
                            current,
                            sync_backup=True,
                        )
                    except Exception:
                        logger.exception(
                            "Failed to restore upload indexes after reservation failed for %s",
                            upload_id,
                        )
                    logger.exception("Failed to reserve upload %s against cleanup", upload_id)
                    return None
                current_info = dict(updated_index[matching_keys[0]])

            resolved = dict(current_info)
            resolved.setdefault("id", upload_id)
            resolved["path"] = path
            resolved.setdefault("name", os.path.basename(path))
            resolved.setdefault("original_name", resolved["name"])
            resolved.setdefault("mime", mimetypes.guess_type(path)[0] or "application/octet-stream")
            if resolved.get("hash") and not resolved.get("checksum_sha256"):
                resolved["checksum_sha256"] = resolved["hash"]
            if resolved.get("uploaded_at") and not resolved.get("created_at"):
                resolved["created_at"] = resolved["uploaded_at"]
            return resolved

    def _renamed_upload_index_key(self, key: str, info: Dict[str, Any], old_owner: str, new_owner: str) -> str:
        """Return the storage key to use after renaming an owned upload row.

        Harden against usernames with colons by using the explicit metadata
        fields instead of trying to parse the key string.
        """
        file_hash = info.get("hash")
        if file_hash:
            return f"{new_owner}:{file_hash}"

        # Fallback for rows without an explicit hash (should not happen in modern Pantheon)
        if isinstance(key, str) and ":" in key:
            # Join all but the last part if there are multiple colons
            parts = key.rsplit(":", 1)
            if len(parts) == 2:
                owner_part, rest = parts[0], parts[1]
                if owner_part.strip().lower() == old_owner.strip().lower():
                    return f"{new_owner}:{rest}"
        return key

    def _unique_upload_index_key(self, base_key: str, used_keys: set, reserved_keys: set, info: Dict[str, Any]) -> str:
        """Choose a deterministic collision key without overwriting an existing row."""
        if base_key not in used_keys and base_key not in reserved_keys:
            return base_key

        upload_id = str(info.get("id") or "renamed").strip() or "renamed"
        candidate = f"{base_key}:{upload_id}"
        if candidate not in used_keys and candidate not in reserved_keys:
            return candidate

        index = 2
        while True:
            candidate = f"{base_key}:{upload_id}:{index}"
            if candidate not in used_keys and candidate not in reserved_keys:
                return candidate
            index += 1

    def rename_owner(self, old_owner: str, new_owner: str) -> int:
        """Rename upload metadata ownership from old_owner to new_owner.

        Upload rows are keyed by owner-qualified hashes for dedupe and also
        carry an `owner` field for access checks. Both must move together when
        usernames change.
        """
        old_owner_normalized = str(old_owner or "").strip().lower()
        new_owner = str(new_owner or "").strip()
        if not old_owner_normalized or not new_owner:
            return 0
        if old_owner_normalized == new_owner.lower():
            return 0

        uploads_db_path = os.path.join(self.upload_dir, "uploads.json")
        with self._index_lock:
            # `P3-16`: strict. The `if not current` shortcut below happens to
            # stop an unreadable index (read as `{}`) from being written back,
            # but that is a "nothing to rename" early return, not a safety
            # check — it would stop protecting anything the day someone made
            # the rename handle an empty index. The caller wraps this in a
            # try/except, so raising here skips the rename and keeps the file.
            current = self._load_upload_index(fail_on_error=True)
            if not current:
                return 0

            updated = {}
            renamed = 0
            original_keys = set(current.keys())

            for key, info in current.items():
                new_key = key
                new_info = info
                if isinstance(info, dict) and str(info.get("owner", "")).strip().lower() == old_owner_normalized:
                    new_info = dict(info)
                    new_info["owner"] = new_owner
                    base_key = self._renamed_upload_index_key(key, new_info, old_owner_normalized, new_owner)
                    new_key = self._unique_upload_index_key(
                        base_key,
                        set(updated.keys()),
                        original_keys - {key},
                        new_info,
                    )
                    if new_key != base_key:
                        logger.warning(
                            "Upload owner rename key collision for %s -> %s at %s; preserving row as %s",
                            old_owner_normalized,
                            new_owner,
                            base_key,
                            new_key,
                        )
                    renamed += 1
                updated[new_key] = new_info

            if renamed:
                # The backup too: recovered from, it would file them under a
                # name that may be somebody else's by then.
                self._atomic_write_json(uploads_db_path, updated, sync_backup=True)
            return renamed

    @staticmethod
    def _file_in_id_dir(id_dir: str, stored_name: Optional[str]) -> Optional[str]:
        """The upload inside a `P21-03` id directory.

        The row's ``stored_name`` when it is there; otherwise the directory's one
        regular file that is not a sidecar something wrote beside it (the PDF
        form reader writes ``<pdf>.fields.json``). Anything else is ambiguous
        and answers ``None`` rather than guessing.
        """
        if stored_name and os.path.basename(stored_name) == stored_name:
            named = os.path.join(id_dir, stored_name)
            if os.path.isfile(named) and not os.path.islink(named):
                return named
        try:
            entries = [
                os.path.join(id_dir, entry)
                for entry in os.listdir(id_dir)
                if not entry.endswith(".fields.json")
            ]
        except OSError:
            return None
        files = [p for p in entries if os.path.isfile(p) and not os.path.islink(p)]
        return files[0] if len(files) == 1 else None

    def _find_upload_path(self, upload_id: str, stored_name: Optional[str] = None) -> Optional[str]:
        """Find an upload file by ID while staying inside upload_dir.

        `P21-03`: a file named for its id (every upload before the row), or the
        file inside a directory named for its id (every upload since). The id is
        what is looked for either way; *stored_name* only picks the file inside.
        """
        if not self.validate_upload_id(upload_id):
            return None

        candidates: list[str] = []

        def _take(path: Optional[str]) -> bool:
            if not path or not os.path.isfile(path) or not self._inside_upload_dir(path):
                return True
            real_path = os.path.realpath(path)
            if real_path not in candidates:
                candidates.append(real_path)
                if len(candidates) > 1:
                    logger.warning(
                        "Upload ID %s resolves to multiple physical files",
                        upload_id,
                    )
                    return False
            return True

        direct = os.path.join(self.upload_dir, upload_id)
        if os.path.isfile(direct) and self._inside_upload_dir(direct):
            candidates.append(os.path.realpath(direct))

        for root, dirs, files in os.walk(self.upload_dir, followlinks=False):
            is_junction = getattr(os.path, "isjunction", lambda _path: False)
            dirs[:] = [
                directory
                for directory in dirs
                if not os.path.islink(os.path.join(root, directory))
                and not is_junction(os.path.join(root, directory))
            ]
            if upload_id in files:
                if not _take(os.path.join(root, upload_id)):
                    return None
            if upload_id in dirs:
                id_dir = os.path.join(root, upload_id)
                if not _take(self._file_in_id_dir(id_dir, stored_name)):
                    return None
        return candidates[0] if candidates else None

    def resolve_upload(
        self,
        upload_id: str,
        owner: Optional[str] = None,
        auth_manager: Any = None,
        allow_admin: bool = True,
    ) -> Optional[Dict[str, Any]]:
        """Resolve and reserve an upload only if the caller may read it.

        This is the owner-aware lookup used by internal processors. Public
        download routes already perform owner checks; chat/document paths must
        do the same before reading file bytes server-side. Reservation shares
        cleanup's lifecycle lock and prevents a newly persisted reference from
        racing final deletion.
        """
        return self.reserve_upload(
            upload_id,
            owner=owner,
            auth_manager=auth_manager,
            allow_admin=allow_admin,
        )
    
    def cleanup_rate_limits(self):
        """Remove stale entries from upload_rate_log."""
        now = time.time()
        removed_ips = 0
        removed_timestamps = 0
        # `P12-05b`. The same window `save_upload` counts against, or a shortened
        # window here would drop timestamps the enforcement path still needs and
        # hand the caller back the quota it had just spent.
        rate_window = self.effective_upload_rate_window()
        
        with self._upload_rate_lock:
            ips_to_delete = []
            for ip, timestamps in list(self.upload_rate_log.items()):
                new_ts = [t for t in timestamps if now - t < rate_window]
                removed = len(timestamps) - len(new_ts)
                removed_timestamps += removed
                if new_ts:
                    self.upload_rate_log[ip] = new_ts
                else:
                    ips_to_delete.append(ip)
            
            for ip in ips_to_delete:
                del self.upload_rate_log[ip]
                removed_ips += 1
            
            if len(self.upload_rate_log) > self._upload_rate_max_entries:
                sorted_ips = sorted(
                    self.upload_rate_log.items(),
                    key=lambda item: max(item[1]) if item[1] else 0,
                    reverse=True
                )
                keep = dict(sorted_ips[:self._upload_rate_max_entries])
                dropped = len(self.upload_rate_log) - len(keep)
                self.upload_rate_log = keep
                logger.info(f"Rate-limit dict size exceeded. Dropped {dropped} oldest IP entries.")
        
        logger.info(f"Rate-limit cleanup: removed {removed_ips} IPs, {removed_timestamps} timestamps.")
    
    def get_upload_stats(self) -> Dict[str, Any]:
        """Get statistics about uploaded files."""
        try:
            total_files = 0
            total_size = 0
            file_types = {}
            
            files = self._load_upload_index()
            if files:
                total_files = len(files)
                for file_info in files.values():
                    total_size += file_info.get("size", 0)
                    mime = file_info.get("mime", "unknown")
                    file_types[mime] = file_types.get(mime, 0) + 1
            
            return {
                "total_files": total_files,
                "total_size": total_size,
                "total_size_mb": round(total_size / (1024 * 1024), 2),
                "file_types": file_types,
                "cleanup_days": self.cleanup_days
            }
        except Exception as e:
            logger.error(f"Failed to get upload stats: {e}")
            return {"error": str(e)}
    
    def save_upload(self, u: UploadFile, client_ip: str, owner: str = None) -> dict:
        """Save uploaded file with enhanced security and organization."""
        # Rate limiting
        now = time.time()
        rate_limit = self.effective_upload_rate_limit(owner)
        rate_window = self.effective_upload_rate_window(owner)
        with self._upload_rate_lock:
            if client_ip not in self.upload_rate_log:
                self.upload_rate_log[client_ip] = []
            
            self.upload_rate_log[client_ip] = [
                timestamp for timestamp in self.upload_rate_log[client_ip]
                if now - timestamp < rate_window
            ]
            
            if len(self.upload_rate_log[client_ip]) >= rate_limit:
                raise HTTPException(
                    status_code=429,
                    detail="Too many uploads at once. Wait a moment."
                )
            
            self.upload_rate_log[client_ip].append(now)
            self._upload_rate_counter += 1
        
        if self._upload_rate_counter % 100 == 0:
            self.cleanup_rate_limits()
        
        # Validate file size
        file_obj = u.file
        file_obj.seek(0, 2)
        file_size = file_obj.tell()
        file_obj.seek(0)
        
        if file_size == 0:
            raise HTTPException(400, "File is empty")
            
        max_upload_size = self.effective_max_upload_size(owner)
        if file_size > max_upload_size:
            raise HTTPException(
                status_code=400,
                detail=f"File size exceeds {format_byte_limit(max_upload_size)} limit"
            )
        
        # Get original filename and sanitize it
        original_filename = u.filename or f"upload_{int(time.time())}"
        # `P21-03`. Three names, each for one job. `display` is the person's
        # own (no folder, no invisible characters) and is what they and the
        # model are shown; `safe_filename` stays the ASCII form every type
        # decision below was written against (`name` in the row, so the MIME
        # guess, the image/SVG gates and the gallery's extension coercion read
        # exactly what they read before); the file on disk gets
        # `stored_name(display)` further down.
        display = display_name(original_filename) or f"upload_{int(time.time())}"
        safe_filename = secure_filename(display)
        
        # Detect content type
        content_type = self.detect_content_type(file_obj, safe_filename)

        # There is deliberately no upload type blocklist here. is_safe_file_type()
        # and both of its 9-entry lists (MIME and extension) were deleted under
        # .pantheon/DECISIONS.md D-2026-08-26-01: nothing on the server executes an
        # upload, UPLOAD_DIR is not under the only static mount (app.py mounts
        # /static alone), a named download forces Content-Disposition: attachment,
        # and X-Content-Type-Options: nosniff plus the app CSP apply. `.svg` — the
        # one real stored-XSS vector in this area — was never in either list, so the
        # check was not buying what it looked like it bought. What that costs is
        # written down in the decision: the extension half was libmagic-independent
        # and did catch `.exe` on every install.
        #
        # One caveat, stated because it is already true rather than hypothetical:
        # the `?thumb=1` branch (routes/upload_routes.py) returns a FileResponse
        # with no `filename=`, so it forces no disposition. It is not a live vector
        # — the bytes are a PIL-regenerated JPEG, nosniff is set, and uploads now
        # carry a sandbox CSP from core/middleware.py — but "every download forces
        # attachment" is true of the named-file path only.
        #
        # Reopen the decision — and restore the check with `.svg` in it — if a
        # second user account appears, if an exec path over UPLOAD_DIR appears, or
        # if any route starts serving unmodified upload bytes without disposition.

        # Calculate file hash for deduplication
        file_hash = self.calculate_file_hash(file_obj)
        
        # Check for duplicate files.
        # The duplicate-detection lookup AND the write must both happen
        # under _index_lock: a duplicate upload racing with a new-entry
        # insert must not overwrite a newer snapshot of the index with
        # the stale one read before the insert.
        uploads_db_path = os.path.join(self.upload_dir, "uploads.json")
        existing_file = None
        existing_key = None
        with self._index_lock:
            try:
                existing_files = self._load_upload_index(fail_on_error=True)
            except ValueError:
                # `P3-16`. Tolerance is fine *here* and stated rather than
                # inherited from a default: this snapshot only answers "is this
                # a duplicate", and "no" is a safe answer that costs one
                # re-upload. Nothing derived from it is written — the stale-key
                # cleanup below takes its own strict read.
                existing_files = {}
            stale_keys = []
            for key, info in existing_files.items():
                # `B77`: the comparison used to be hash + owner alone, so
                # uploading `notes.md` and then a byte-identical `config.yaml`
                # returned `id=<same>.md name=notes.md mime=text/markdown` —
                # the second file served under the first file's identity.
                # Driven end to end, that is not cosmetic: `_process_text_file`
                # takes the fence language and the `[Type: …]` label from the
                # stored path, so YAML rendered as markdown; the composer chip
                # showed the wrong filename; `download_file` set
                # `Content-Disposition: filename=notes.md`; and
                # `build_user_content` told the model it had received a file the
                # user did not attach.
                #
                # The name is compared through `upload_display_name` — the same
                # derivation `build_user_content` uses to decide what the model
                # is told — so "the dedup considers these the same file" and
                # "the model would be told the same thing" cannot come apart
                # (`Law 13`). Re-sanitised on both sides because a row may carry
                # only the raw `original_name`, and `secure_filename` is
                # idempotent on an already-safe name. `P21-03`: that is now the
                # rule for rows written before it; a row carrying the person's
                # own `display_name` is compared on it exactly
                # (`_same_upload_name`).
                #
                # The row suggested keying on hash + *extension*. That does not
                # fix the row's own headline case: two projects' `LICENSE` (and
                # `LICENSE` vs `COPYING`) are both extensionless, so they would
                # still collapse. Measured before changing anything.
                #
                # The early `break` is gone deliberately: several rows can now
                # share a hash, and the dead ones past the first live match
                # still have to be swept. The scan is dict comparisons over an
                # index `_load_upload_index` has already parsed in full, so the
                # JSON read dominates either way.
                if info.get("hash") != file_hash or info.get("owner") != owner:
                    continue
                stored_path = info.get("path")
                if not (stored_path and os.path.exists(stored_path)
                        and self._inside_upload_dir(stored_path)):
                    # Dead row. Staleness is a property of the file, not of the
                    # name, so this stays keyed on hash + owner exactly as it
                    # was — narrowing it to same-name rows would leave the other
                    # names' dead rows behind.
                    stale_keys.append(key)
                    continue
                if existing_file is None and self._same_upload_name(
                    info, display, safe_filename
                ):
                    existing_key = key
                    existing_file = info
            if stale_keys:
                try:
                    # `P3-16`. The snapshot above was read tolerantly, which is
                    # right for the duplicate lookup — "no duplicates" is a
                    # harmless answer — and wrong to write back: an unreadable
                    # index reads as `{}`, and persisting that replaces every
                    # upload record with nothing. Re-read strictly and remove
                    # only the stale keys, so a read that failed raises here
                    # (caught below) instead of becoming the file.
                    current = dict(self._load_upload_index(fail_on_error=True))
                    for key in stale_keys:
                        current.pop(key, None)
                    self._atomic_write_json(uploads_db_path, current)
                    logger.info("Removed %d stale upload index entries for missing duplicates", len(stale_keys))
                except Exception as e:
                    logger.warning(f"Failed to remove stale upload index entries: {e}")
        if existing_file:
            logger.info(f"Duplicate file upload detected: {original_filename} -> {existing_file['id']}")

            existing_file["last_accessed"] = datetime.now().isoformat()
            with self._index_lock:
                try:
                    # `P3-16`: strict, because this snapshot is written back
                    # below. An unreadable index reads as `{}` tolerantly, and
                    # writing that back erases every upload record.
                    current = self._load_upload_index(fail_on_error=True)
                    # Re-resolve the key inside the lock: a concurrent
                    # insert can have changed the dict's keys.
                    live_key = existing_key
                    if live_key not in current:
                        for k, v in current.items():
                            # `B77`: the name belongs in this predicate too. It
                            # is the same question as the lookup above, and a
                            # re-resolution that dropped it would hand the
                            # write-back a different file's row precisely in the
                            # race the strict re-read exists to survive.
                            if (v.get("hash") == file_hash
                                    and v.get("owner") == owner
                                    and self._same_upload_name(v, display, safe_filename)):
                                live_key = k
                                existing_file = v
                                break
                    if live_key is None:
                        # No matching entry anymore (e.g. cleaned up between
                        # the outer read and the write). Fall through to the
                        # fresh-insert path below; release the lock first.
                        raise LookupError("upload entry vanished mid-dedupe")
                    existing_file["last_accessed"] = datetime.now().isoformat()
                    existing_file.setdefault("checksum_sha256", file_hash)
                    # `B404`: a row from before the kind was recorded gets it
                    # here, since this write-back is happening anyway.
                    existing_file["kind"] = upload_kind(existing_file)
                    if existing_file.get("uploaded_at"):
                        existing_file.setdefault("created_at", existing_file["uploaded_at"])
                    current[live_key] = existing_file
                    self._atomic_write_json(uploads_db_path, current)
                except LookupError:
                    existing_file = None
                except Exception as e:
                    logger.warning(f"Failed to update uploads database: {e}")

            if existing_file:
                return {
                    "id": existing_file["id"],
                    "path": existing_file["path"],
                    "mime": existing_file["mime"],
                    "size": existing_file["size"],
                    # `name` is the sanitized name on the fresh-insert path
                    # (that path returns `file_metadata` whole) and was the raw
                    # `original_name` here, so the *same* file uploaded twice
                    # came back as `my_report_final.txt` and then `my report
                    # (final).txt`. Two spellings of one identity is the same
                    # defect `B77` names, one layer down. Both keys now carry
                    # what the fresh path puts in them.
                    "name": existing_file.get("name") or existing_file["original_name"],
                    "original_name": existing_file.get("original_name")
                    or existing_file.get("name"),
                    # `P21-03`: what the person and the model are shown, and
                    # the name the bytes are stored under.
                    "display_name": upload_display_name(existing_file),
                    "stored_name": existing_file.get("stored_name")
                    or os.path.basename(existing_file["path"]),
                    "hash": file_hash,
                    "checksum_sha256": existing_file.get("checksum_sha256") or file_hash,
                    "uploaded_at": existing_file["uploaded_at"],
                    "created_at": existing_file.get("created_at") or existing_file["uploaded_at"],
                    "owner": existing_file.get("owner"),
                    "width": existing_file.get("width"),
                    "height": existing_file.get("height"),
                    "kind": upload_kind(existing_file),   # `B404`
                    "is_duplicate": True
                }
        
        # Generate unique ID and determine save location
        file_id = _build_upload_id(safe_filename)
        
        # Create date-based directory structure
        upload_dir = self.get_upload_dir()
        # `P21-03`. Was `<date>/<id>` — a 32-hex name, which is what the agent
        # was handed as the path of a file the person called something else.
        # Now `<date>/<id>/<the person's name, made storable>`: the id is still
        # the key, and still where the file is on disk (`upload_path_matches_id`),
        # and the file itself is readable. The directory is new for every
        # upload, so the readable name never collides and never needs a suffix.
        try:
            id_dir = os.path.join(upload_dir, file_id)
            os.makedirs(id_dir, exist_ok=False)
            file_path = create_unique(id_dir, stored_name(display))
            if not self._inside_upload_dir(file_path):
                raise ValueError("stored path left the upload directory")
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to save file: {str(e)}")
        
        # Save the file
        try:
            with open(file_path, "wb") as f:
                while chunk := file_obj.read(8192):
                    f.write(chunk)
        except Exception as e:
            raise HTTPException(status_code=500, detail=f"Failed to save file: {str(e)}")
        
        # Create file metadata
        created_at = datetime.now().isoformat()
        file_metadata = {
            "id": file_id,
            "path": file_path,
            "mime": content_type,
            "size": file_size,
            "name": safe_filename,
            "hash": file_hash,
            "checksum_sha256": file_hash,
            "original_name": original_filename,
            # `P21-03`. The name the person gave the file, and the name it is
            # stored under. `upload_display_name` reads the first.
            "display_name": display,
            "stored_name": os.path.basename(file_path),
            "uploaded_at": created_at,
            "created_at": created_at,
            "last_accessed": created_at,
            "client_ip": client_ip,
            "owner": owner,
            # `B404`. What the product can make of the file, asked once, here,
            # where the name and the bytes are both in hand and final — not on
            # every download (`X-Upload-Kind`) and every chip click (`HEAD`).
            # The name is the sanitized one the download route always probed.
            "kind": probe_upload_kind(file_path, safe_filename),
        }
        # Capture image dimensions (EXIF-rotated) so the chat thumbnail skeleton
        # can size itself to the right aspect ratio before the bytes arrive.
        if content_type.startswith("image/"):
            try:
                from PIL import Image
                with Image.open(file_path) as _im:
                    file_metadata["width"], file_metadata["height"] = shown_size(_im)
            except Exception as e:
                logger.warning(f"Failed to read image dimensions for {file_id}: {e}")
        
        # Update uploads database
        with self._index_lock:
            try:
                # `P3-16`: strict — a read that failed must not be written
                # back. The exception is caught below, so the upload still
                # succeeds; it just does not get indexed, which is recoverable
                # in a way that an erased index is not.
                current = self._load_upload_index(fail_on_error=True) if os.path.exists(uploads_db_path) else {}
                # `B77`: the key shape does NOT change, so an existing
                # uploads.json needs no migration — every read path here
                # (`get_upload_info`, `reserve_upload`, `resolve_upload`,
                # `_upload_index_keys_for_file`, the download route) already
                # scans rows by field and never parses a key. What changes is
                # that `{owner}:{hash}` can now be taken by a different-named
                # row, so the insert goes through the collision helper that
                # `rename_owner` has always used rather than assigning blind.
                # Reusing it is `Law 14`: the "this key is occupied" machinery
                # already exists, and `_renamed_upload_index_key` already feeds
                # `_unique_upload_index_key`, so owner rename keeps working on a
                # hash that now has two rows without a line of change.
                #
                # Blind assignment was also a latent row-loss: the duplicate
                # lookup above reads the index *tolerantly* and answers `{}` on
                # a corrupt read, so a corrupt-then-recovered index could reach
                # here with a live row already at this key and overwrite it.
                base_key = f"{owner}:{file_hash}" if owner else file_hash
                storage_key = self._unique_upload_index_key(
                    base_key, set(current.keys()), set(), file_metadata
                )
                current[storage_key] = file_metadata
                self._atomic_write_json(uploads_db_path, current)
            except Exception as e:
                logger.warning(f"Failed to update uploads database: {e}")
        
        logger.info(f"File uploaded successfully: {original_filename} ({file_size} bytes)")
        return file_metadata
