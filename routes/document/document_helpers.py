# SPDX-License-Identifier: AGPL-3.0-or-later
"""document_helpers.py — Pydantic models, doc serializers, owner gating, file-locator helpers shared with document_routes.py."""

"""Document routes — CRUD for living documents with version history."""

from src.owner_ids import owned as _owned  # `B2551`: account id first
import logging
import os
import re
from typing import Any, Dict, Optional

from fastapi import HTTPException, Request
from pydantic import BaseModel

from core.database import Document, DocumentVersion
from core.database import Session as DbSession
from src import page_layout
from src.upload_handler import UploadHandler

logger = logging.getLogger(__name__)


# ---- Request schemas ----

class DocumentCreate(BaseModel):
    session_id: Optional[str] = None
    title: str = "Untitled"
    language: Optional[str] = None
    content: str = ""
    # `P21-03`. The file a browser-side import read this content from, as the
    # person named it. Optional — a document typed from scratch has none — and
    # passed through `file_names.display_name` before it is stored.
    source_name: Optional[str] = None
    # `B997`. The library folder that was open when the person imported this
    # (`'Clients/Acme'`); none, or `''`, is Unfiled. Read by the folders'
    # own `normalize_folder_path`, so a name it refuses is a 400 here too.
    folder: Optional[str] = None
    # `B1325`. How the text was made: `authored_here` (typed in this editor),
    # `imported` or `derived`. Optional; `document_provenance.resolve_created`
    # decides, and a file's name always means `imported`.
    provenance: Optional[str] = None
    # `B2558`. The page (`src/page_layout.py`): a template's copy starts with
    # its template's. None: the locale's paper and nothing else.
    layout: Optional[Dict[str, Any]] = None
    # `B2559`. The template this copy was filled from: the document records
    # it, its version and the parts of the page it locks. The server reads
    # all three from the template; one the caller cannot use is refused.
    template_id: Optional[str] = None

class DocumentUpdate(BaseModel):
    content: str
    summary: Optional[str] = None
    force_version: bool = False
    # `B2557`. The words the editor last had from the server. A save whose
    # base the document no longer matches is refused with the newer copy
    # (`409`), so two people editing a shared document never quietly write
    # over each other; the editor keeps its own words. None: no check.
    base: Optional[str] = None

class LayoutUpdate(BaseModel):
    # `B2558`. The whole page setup, or None to go back to no layout.
    layout: Optional[Dict[str, Any]] = None

class DocumentPatch(BaseModel):
    title: Optional[str] = None
    language: Optional[str] = None
    session_id: Optional[str] = None  # link/unlink document to a session


# ---- Helpers ----

def _locked_parts(stored):
    try:
        return page_layout.clean_parts(stored)
    except page_layout.LayoutError:
        return []


def _doc_to_dict(doc: Document) -> Dict[str, Any]:
    out = {
        "id": doc.id,
        "session_id": doc.session_id,
        "title": doc.title,
        "language": doc.language,
        "current_content": doc.current_content,
        "version_count": doc.version_count,
        "is_active": doc.is_active,
        "archived": bool(getattr(doc, "archived", False)),
        # `P21-01`. NULL is Unfiled.
        "folder": getattr(doc, "folder", None) or None,
        "created_at": (doc.created_at.isoformat() + "Z") if doc.created_at else None,
        "updated_at": (doc.updated_at.isoformat() + "Z") if doc.updated_at else None,
        # Source-email provenance (set when doc was created from an email
        # attachment) — drives the "Send signed reply" menu item.
        "source_email_uid":        getattr(doc, "source_email_uid", None),
        "source_email_folder":     getattr(doc, "source_email_folder", None),
        "source_email_account_id": getattr(doc, "source_email_account_id", None),
        "source_email_message_id": getattr(doc, "source_email_message_id", None),
        # `P21-03`. The file this document was made from, as its owner named it.
        "source_name":             getattr(doc, "source_name", None),
        # `B1325`. How its text was made; NULL (older than the column) is
        # read as `imported`.
        "provenance":              getattr(doc, "provenance", None),
        # `B2558`. The page: paper, margins, header and footer, page numbers.
        "layout":                  page_layout.loads(getattr(doc, "layout", None)),
        # `B2559`. The template it was made from, which version, and the
        # parts of the page that template locks.
        "template_id":             getattr(doc, "template_id", None),
        "template_version":        getattr(doc, "template_version", None),
        "locked_parts":            _locked_parts(getattr(doc, "locked_parts", None)),
    }
    # `P23-08` (DOCS-M-6). On a document made from a PDF only: whether its
    # pages can be drawn here (`render-pages`), so the editor shows the text
    # at once instead of asking for a 503. Absent on every other document.
    from src.pdf_form_doc import find_source_upload_id
    if find_source_upload_id(doc.current_content or ""):
        from src.pdf_runtime import pdf_page_view_available
        out["can_render_pages"] = pdf_page_view_available()
    return out

def _version_to_dict(v: DocumentVersion) -> Dict[str, Any]:
    from src.document_access import version_author
    return {
        "id": v.id,
        "document_id": v.document_id,
        "version_number": v.version_number,
        "content": v.content,
        "summary": v.summary,
        "source": v.source,
        "created_at": v.created_at.isoformat() if v.created_at else None,
        # `B2557`: whose save it was, now that more than one person saves.
        "author": version_author(v),
    }


def _open_doc(db, user: Optional[str], doc_id: str, at_least: str = "viewer"):
    """`B2557`. The caller's document, or one shared with them at
    `at_least` or higher (`src/document_access.py`); otherwise the 404 a
    missing document gets, or a 403 that says what their role allows."""
    from src.design_access import AccessRefused
    from src.document_access import document_access
    try:
        return document_access(db, user, doc_id, at_least)
    except AccessRefused as e:
        raise HTTPException(e.status, e.sentence)


def _doc_for(access, db) -> Dict[str, Any]:
    """A document as its reader sees it: its own, with how many it is shared
    with (`share_count`, so the editor sends its `base` once others can edit
    it), or shared (`shared`: whose and as what)."""
    from src.document_access import counts, shared_view
    out = _doc_to_dict(access.doc)
    shared = shared_view(access)
    if not shared:
        out["share_count"] = counts(db, access.user).get(access.doc.id, 0)
    else:
        out["shared"] = shared
        # The owner's thread of work: the chat and the mail it came from.
        for key in ("session_id", "folder", "source_email_uid", "source_email_folder",
                    "source_email_account_id", "source_email_message_id"):
            out[key] = None
    return out


def _verify_doc_owner(db, doc: Document, user: str):
    """Verify `user` owns this document. Raise 404 if not.

    Documents now carry their own `owner` column, so a doc whose session
    was deleted (session_id → NULL) can still prove ownership and stay
    openable / cloneable. We trust that column first and only fall back to
    the session join for any not-yet-backfilled legacy row.
    """
    if user is None:
        raise HTTPException(403, "Authentication required")
    if doc.owner is not None:
        # `B2551`: the owner's account id first, the name where it has none.
        from src.owner_ids import owns
        if not owns(doc, user):
            raise HTTPException(404, "Document not found")
        return
    # Legacy fallback: derive ownership from the linked session.
    if not doc.session_id:
        raise HTTPException(404, "Document not found")
    session = db.query(DbSession).filter(DbSession.id == doc.session_id).first()
    if not session or session.owner != user:
        raise HTTPException(404, "Document not found")


def _owner_session_filter(q, user):
    """Restrict a documents query to those owned by `user`.

    Documents now carry their own `owner` column (backfilled at boot from
    the linked session, or assigned to the admin user for legacy/orphaned
    docs). We filter on that directly rather than on a session join, so a
    document whose session was deleted (session_id → NULL) still shows up
    for its owner instead of silently vanishing from the Library + search.

    The owner backfill runs in init_db before the app serves requests, so
    by the time this filter is live there are no NULL-owner rows to leak;
    we therefore match the owner strictly for authenticated callers.

    `B1271`. `""` used to mean *every owner* — the answer `require_user` gave
    under auth-off, a loopback bypass or first run until `D-2026-10-07-02` §2.
    It answers a person or refuses now, and every caller here passes what it
    or `get_current_user` returned, so no caller can hand this `""`: the
    branch was removed (`Law 13`) and no person matches nothing."""
    if not user:
        return q.filter(False)
    return q.filter(_owned(Document, user))


def _pdf_export_name(title, variant: str, fallback: str = "form") -> str:
    """The name a form PDF leaves Pantheon under: the document's title, then
    what was done to it — `Q3 Board Pack – final (v2) (signed).pdf`.

    `B1007`. This was `_slug`, which kept `[A-Za-z0-9._-]` and dropped every
    other letter, so `Q3 Board Pack – final (v2)` went out as
    `Q3_Board_Pack_final_v2_signed.pdf` and `схема договора` as
    `form_signed.pdf` — the name a recipient saw on the signed reply and the
    name the annotated export downloaded under. It is `src/file_names`' answer
    now, as every other name a person's file leaves under (`P21-03`, `B1000`):
    `display_name`, with a `/` in a title kept as `_` rather than read as a
    folder (`B1000`'s rule for a document attached by its title), and a `.pdf`
    the title already ends in not doubled. Making it storable on disk and safe
    in a header is the caller's door's job (`stored_name`,
    `attachment_disposition`), not this name's.
    """
    import re as _re
    from src.file_names import DISPLAY_NAME_MAX_CHARS, display_name

    tail = f" ({variant}).pdf"
    base = str(title or "").replace("/", "_").replace("\\", "_")
    base = display_name(base, "")
    base = _re.sub(r"\.pdf$", "", base, flags=_re.IGNORECASE).strip()
    # Cut the title, not the tail: a long title still says it was signed.
    base = base[: DISPLAY_NAME_MAX_CHARS - len(tail)].rstrip() or fallback
    return display_name(base + tail, fallback + tail)


# DPI scale for the interactive PDF view. ~150 DPI (2x of 72 PDF user-units).
_PDF_RENDER_SCALE = 2.0


def _upload_path_inside(upload_dir: str, path: str) -> bool:
    base = os.path.realpath(upload_dir)
    p = os.path.realpath(path)
    try:
        return os.path.commonpath([base, p]) == base
    except Exception:
        return False


def _resolve_user_upload_path(
    upload_handler: Any,
    upload_id: str,
    owner: Optional[str],
    auth_manager=None,
) -> Optional[str]:
    """Resolve an upload id to a filesystem path the caller may read."""
    if upload_handler is None:
        return None
    resolved = upload_handler.resolve_upload(
        upload_id,
        owner=owner,
        auth_manager=auth_manager,
    )
    if not isinstance(resolved, dict) or not resolved:
        return None
    path = resolved.get("path")
    upload_dir = getattr(upload_handler, "upload_dir", None)
    if path and upload_dir and not _upload_path_inside(upload_dir, path):
        logger.warning("Upload path outside upload directory: %s", path)
        return None
    return path


def _assert_pdf_marker_upload_owned(
    request: Request,
    content: str,
    user: Optional[str],
    upload_handler: Any,
) -> None:
    """Reject document content whose pdf_source marker points at another user's upload."""
    if upload_handler is None:
        return
    from src.pdf_form_doc import find_source_upload_id

    upload_id = find_source_upload_id(content or "")
    if not upload_id:
        return
    auth_manager = getattr(getattr(request.app, "state", None), "auth_manager", None)
    if not _resolve_user_upload_path(upload_handler, upload_id, user, auth_manager):
        raise HTTPException(
            400,
            "Document PDF marker references an upload you do not own",
        )


def _derive_title(content: str) -> str:
    """Derive a title from document content."""
    import re
    if not isinstance(content, str):
        return "Untitled"
    text = content.strip()
    if not text:
        return "Untitled"

    # Markdown header
    md = re.match(r'^#{1,3}\s+(.+)', text, re.MULTILINE)
    if md:
        title = md.group(1).strip()
        if len(title) > 50:
            title = title[:48] + "…"
        return title

    # HTML heading
    html = re.search(r'<h[1-3][^>]*>([^<]+)</h[1-3]>', text, re.IGNORECASE)
    if html:
        title = html.group(1).strip()
        if len(title) > 50:
            title = title[:48] + "…"
        return title

    # First non-empty line (if short enough)
    for line in text.split('\n'):
        line = line.strip()
        if line and 2 <= len(line) <= 60:
            title = re.sub(r'[:#*`]+$', '', line).strip()
            if title and len(title) > 50:
                title = title[:48] + "…"
            return title or "Untitled"

    return "Untitled"
