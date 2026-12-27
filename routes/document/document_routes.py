# SPDX-License-Identifier: AGPL-3.0-or-later
"""Document routes — CRUD for living documents with version history."""

from src.row_hold import take
from src.owner_ids import account_id_of, owned as _owned  # `B2551`: account id first; `B2557`: version authors
import asyncio
import uuid
import logging
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional

from fastapi import APIRouter, HTTPException, Query, Request, UploadFile, File, Form

from sqlalchemy import case, func, or_
from core.database import SessionLocal, Document, DocumentVersion
from core.database import Session as DbSession
from src.auth_helpers import get_current_user
from src.chat_helpers import CHAT_GONE   # `B1216`
from src.session_search import escape_like_pattern   # `B1995`, as the chat and Gallery searches (`B2004`)
# `P21-03`: one answer to "what is this file called" for every door.
from src.file_names import (
    attachment_disposition, display_name, document_title, split_extension, upload_display_name,
)
from src.document_provenance import resolve_created  # `B1325`
from src import page_layout  # `B2558`

logger = logging.getLogger(__name__)


def _get_session_or_404(db, session_id: str, user: Optional[str]):
    session = db.query(DbSession).filter(DbSession.id == session_id).first()
    if not session:
        raise HTTPException(404, CHAT_GONE)
    if user and session.owner != user:
        raise HTTPException(404, CHAT_GONE)
    return session


def _aggregate_language_facets(lang_rows):
    """Sum document counts per display language for the library facet.

    NULL-language and explicit "text" rows share the "text" bucket (the
    language filter treats them as one), so they must be ADDED. The old dict
    comprehension keyed both to "text", silently overwriting one group and
    undercounting the facet versus what the filter actually returns.
    """
    out = {}
    for lang, cnt in lang_rows:
        key = lang or "text"
        out[key] = out.get(key, 0) + cnt
    return out


def _library_language_for_document(doc: Document) -> str:
    """Return the display language used by the document library.

    PDF documents are stored as markdown wrappers so the editor can preserve
    extracted text, form fields, and annotations. The library should still
    identify them as PDFs instead of exposing that internal wrapper format.
    """
    from src.pdf_form_doc import find_source_upload_id

    if find_source_upload_id(doc.current_content or ""):
        return "pdf"
    return doc.language or "text"


def _email_source_key(content: str) -> tuple[str, str]:
    """Return the source email identity embedded in an email draft document."""
    import re

    text = content or ""
    uid_m = re.search(r"(?im)^X-Source-UID:\s*(.+?)\s*$", text)
    folder_m = re.search(r"(?im)^X-Source-Folder:\s*(.+?)\s*$", text)
    uid = (uid_m.group(1).strip() if uid_m else "")
    folder = (folder_m.group(1).strip() if folder_m else "INBOX")
    return uid, folder


from routes.document_helpers import (
    DocumentCreate, DocumentUpdate, DocumentPatch, LayoutUpdate,
    _doc_to_dict, _version_to_dict, _open_doc, _doc_for,
    _verify_doc_owner, _owner_session_filter,
    _pdf_export_name, _resolve_user_upload_path, _assert_pdf_marker_upload_owned, _derive_title,
    _PDF_RENDER_SCALE,
)


def _import_folder(raw: Optional[str]) -> Optional[str]:
    """`B997`. The folder an import is filed into, read before anything is saved.

    Every library import door takes the folder that was open, so a file imported
    from inside *Clients/Acme* lands there instead of in Unfiled. Read by the
    folders' own normaliser (`Law 7`), and up front: a path it refuses is a 400
    before `save_upload` has written a byte or charged the rate limiter.
    """
    from src.document_folders import FolderError, normalize_folder_path
    if raw is not None and not isinstance(raw, str):
        # FastAPI and pydantic hand these routes a string or None. Anything
        # else is the `Form(None)` default object itself, which is what a
        # handler called directly (not through a request) receives: no folder.
        raw = None
    try:
        return normalize_folder_path(raw)
    except FolderError as e:
        raise HTTPException(e.status, e.message)


def _file_imported_document(db, doc: Document, user: Optional[str],
                            folder: Optional[str]) -> None:
    """`B997`. File a document an import just made; the caller commits.

    Scoped the way the folder routes scope (`document_folder_routes._scope`), so
    the folder made or used is the importer's own — a path another person also
    uses is a different folder, theirs untouched.
    """
    if not folder:
        return
    from routes.document.document_folder_routes import _scope
    from src.document_folders import file_new_document
    file_new_document(db, _scope(user), doc, folder)


def _document_updated(doc) -> None:
    """`B1862`. `document_updated` for a document a person just edited, after
    the commit — `event_bus.fire_document_updated`, which keeps it to once a
    minute per document and never raises."""
    try:
        from src.event_bus import fire_document_updated
        fire_document_updated(doc.owner, doc.id, doc.title)
    except Exception:
        logger.debug("document_updated event dispatch failed", exc_info=True)


def _made_from(db, user: Optional[str], template_id: Optional[str]) -> Dict[str, Any]:
    """`B2559`. The template a new document was filled from, as the columns
    that record it: its id, its version now and the parts it locks. A template
    this person cannot use is *not found*."""
    if not template_id:
        return {}
    import json as _json
    from src import template_access as ta
    from src.auth_manager_access import shared_auth_manager
    try:
        t, _role = ta.find(db, shared_auth_manager(), user, template_id, "viewer")
    except ta.TemplateRefused as e:
        raise HTTPException(e.status, e.sentence)
    locked = ta.locked_of(t)
    return {"template_id": t.id, "template_version": t.version or 1,
            "locked_parts": _json.dumps(locked) if locked else None}


def setup_document_routes(session_manager, upload_handler=None) -> APIRouter:
    # `H05` — the `document_editor` flag. The UI hid two launchers; the routes
    # answered regardless, and so did the document tools.
    from fastapi import Depends
    from src.feature_gate import require_feature
    router = APIRouter(tags=["documents"],
                       dependencies=[Depends(require_feature("document_editor",
                                                             label="The document editor"))])

    def _reserve_document_uploads(user: Optional[str], content: str) -> None:
        # `B2559`. A picture someone shared with this person through a grant
        # (a brand kit's logo) is theirs to show too; it is reserved for its
        # owner (`brand_kits.reserve_for_copy`).
        from src import brand_kits
        from src.auth_manager_access import shared_auth_manager
        missing_id = brand_kits.reserve_for_copy(upload_handler, shared_auth_manager(), user, content)
        if missing_id:
            raise HTTPException(
                409,
                f"Referenced upload is no longer available: {missing_id}",
            )

    def _locate_current_user_upload(request: Request, upload_id: str, user: Optional[str]):
        if upload_handler is None:
            return None
        auth_manager = getattr(getattr(request.app, "state", None), "auth_manager", None)
        return _resolve_user_upload_path(upload_handler, upload_id, user, auth_manager)

    def _load_pdf_viewer_fitz():
        from src.pdf_runtime import load_pymupdf_for_pdf_viewer

        try:
            return load_pymupdf_for_pdf_viewer()
        except RuntimeError as exc:
            raise HTTPException(503, str(exc)) from exc

    # ---- POST /api/document ----
    @router.post("/api/document")
    def create_document(request: Request, req: DocumentCreate) -> Dict[str, Any]:
        from src.auth_helpers import require_privilege
        user = require_privilege(request, "can_use_documents")
        folder = _import_folder(req.folder)
        db = SessionLocal()
        try:
            # session_id is optional: a doc can be a session-less "library" doc
            # (e.g. files imported from the library) — session_id is nullable and
            # the doc is owner-stamped, so it lives in the library on its own.
            session = None
            if req.session_id:
                # Match the lenient ownership model the rest of the app uses
                # (see _owner_filter): only block when an AUTHENTICATED user is
                # writing into a DIFFERENT user's session. In single-user /
                # unconfigured / localhost-bypass mode, falsey users preserve
                # the existing lenient path.
                session = _get_session_or_404(db, req.session_id, user)

            # If no language was supplied (e.g. cloning a doc whose language
            # was never set), detect it from the content rather than storing
            # NULL — which made the editor fall back to plain text. Defaults
            # to markdown for prose.
            language = req.language
            if not language:
                from src.agent_tools.document_tools import _looks_like_email_document, _sniff_doc_language, _coerce_email_document_content
                language = _sniff_doc_language(req.content)
            else:
                from src.agent_tools.document_tools import _looks_like_email_document, _coerce_email_document_content
            if _looks_like_email_document(req.content, req.title):
                language = "email"

            _reserve_document_uploads(user, req.content)
            _assert_pdf_marker_upload_owned(request, req.content, user, upload_handler)
            # `B2558`. The page a template's copy starts with; a logo in its
            # header is an upload like any picture in the text.
            try:
                layout = page_layout.clean(req.layout)
            except page_layout.LayoutError as e:
                raise HTTPException(400, str(e))
            for region in page_layout.regions(layout):
                _reserve_document_uploads(user, region)
            made_from = _made_from(db, user, req.template_id)

            # Reply drafts are keyed to the source email. If a UI/tool path tries
            # to create a second draft for the same email in the same chat,
            # update the existing draft instead so quoted thread history stays
            # attached to the visible document.
            if language == "email" and req.session_id:
                source_uid, source_folder = _email_source_key(req.content)
                if source_uid:
                    candidates = (
                        db.query(Document)
                        .filter(Document.session_id == req.session_id)
                        .filter(Document.is_active == True)
                        .filter(Document.language == "email")
                        .order_by(Document.updated_at.desc())
                        .limit(25)
                        .all()
                    )
                    for existing in candidates:
                        old_uid, old_folder = _email_source_key(existing.current_content or "")
                        if old_uid != source_uid or old_folder != source_folder:
                            continue
                        take(db, existing, "current_content", "version_count")
                        merged = _coerce_email_document_content(existing.current_content or "", req.content)
                        if existing.current_content != merged:
                            new_ver = (existing.version_count or 1) + 1
                            existing.current_content = merged
                            existing.title = req.title or existing.title
                            existing.version_count = new_ver
                            db.add(DocumentVersion(
                                id=str(uuid.uuid4()),
                                document_id=existing.id,
                                version_number=new_ver,
                                content=merged,
                                summary="Updated existing email draft",
                                source="user",
                            ))
                            db.commit()
                            db.refresh(existing)
                        return _doc_to_dict(existing)

            doc_id = str(uuid.uuid4())
            ver_id = str(uuid.uuid4())

            # `P21-03`. A browser-side import sends the file's name and leaves
            # the title to the server, so the title has one derivation
            # (`file_names.document_title`) whichever door the file came in by.
            # A title the caller did send is kept as sent.
            source_name = display_name(req.source_name) or None
            title = req.title
            if source_name and "title" not in req.model_fields_set:
                title = document_title(source_name)

            doc = Document(
                id=doc_id,
                session_id=req.session_id,
                title=title,
                language=language,
                current_content=req.content,
                version_count=1,
                is_active=True,
                # Stamp ownership directly so the doc survives its session
                # being deleted. Fall back to the session's owner when the
                # request is unauthenticated (single-user / localhost bypass).
                owner=user or (session.owner if session else None),
                # `P21-03`: the browser-side imports (the library, *Import from
                # device*, an attachment opened as text) send the file's name.
                source_name=source_name,
                # `B1325`. The editor's blank document and a new email say
                # `authored_here`; a file's name makes it `imported`; a caller
                # that says nothing gets `derived` (`resolve_created`).
                provenance=resolve_created(req.provenance, source_name=source_name),
                layout=page_layout.dumps(layout),
                **made_from,
            )
            ver = DocumentVersion(
                id=ver_id,
                document_id=doc_id,
                version_number=1,
                content=req.content,
                summary="Initial version",
                source="user",
            )
            db.add(doc)
            db.add(ver)
            _file_imported_document(db, doc, user, folder)   # `B997`
            db.commit()
            db.refresh(doc)
            try:
                from src.event_bus import fire_event
                # `P8-23` / `B602`. Which document. "When a document is created,
                # summarise it" could not be told what to summarise before this.
                fire_event("document_created", doc.owner,
                           {"document_id": doc.id, "title": doc.title})
            except Exception:
                logger.debug("document_created event dispatch failed", exc_info=True)
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to create document: {e}")
            raise HTTPException(500, f"Failed to create document: {e}")
        finally:
            db.close()

    # ---- POST /api/documents/import-pdf ----
    @router.post("/api/documents/import-pdf")
    def import_pdf(
        request: Request,
        file: UploadFile = File(...),
        session_id: Optional[str] = Form(None),
        folder: Optional[str] = Form(None),
    ) -> Dict[str, Any]:
        """Upload a PDF and create the matching Document.

        Detects AcroForm fields — if any, creates a form-backed markdown doc
        (clickable inputs in the PDF view). Otherwise creates a plain PDF doc
        with a `pdf_source` marker so the viewer renders the pages without
        overlays.
        """
        from src.pdf_forms import has_form_fields, extract_fields
        from src.pdf_form_doc import (
            save_field_sidecar,
            create_form_markdown_document,
            create_plain_pdf_document,
        )
        from src.document_processor import _process_pdf, strip_pdf_content_marker
        import os

        from src.auth_helpers import require_privilege
        user = require_privilege(request, "can_use_documents")
        folder = _import_folder(folder)   # `B997`, before the file is saved

        # session_id is optional — a library import isn't tied to a chat. When
        # given, validate it; otherwise the PDF becomes a session-less library
        # doc (the doc creators below already handle a missing session).
        if session_id:
            db = SessionLocal()
            try:
                _get_session_or_404(db, session_id, user)
            finally:
                db.close()

        if upload_handler is None:
            raise HTTPException(500, "Upload handler not configured")

        # `B1154` (f-import: `import-pdf` accepted any file). Measured before
        # this check, through this route: a `.docx`, a PNG, a `.txt` and a PNG
        # named `scan.pdf` each answered 200 and became a "PDF" document whose
        # body was "[PDF processing failed: Stream has ended unexpectedly]"
        # and whose `pdf_source` pointed the page view at a file that is not a
        # PDF. Refused BEFORE a byte is written, as `import-office` below
        # refuses (`B233`): `save_upload` charges the rate limiter and commits
        # the file. The bytes decide (a PDF with no extension is still one);
        # the sentence says what the file is.
        from src.pdf_runtime import PDF_MAGIC_WINDOW, looks_like_pdf, not_a_pdf_reason
        try:
            head = file.file.read(PDF_MAGIC_WINDOW)
            file.file.seek(0)
        except Exception as e:
            logger.error(f"PDF import could not read the upload: {e}")
            raise HTTPException(400, "The uploaded file could not be read")
        if not looks_like_pdf(head):
            raise HTTPException(415, not_a_pdf_reason(display_name(file.filename) or "", head))

        client_ip = request.client.host if request.client else "unknown"
        try:
            meta = upload_handler.save_upload(file, client_ip, owner=user)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"PDF import save_upload failed: {e}")
            raise HTTPException(500, f"Upload failed: {e}")

        upload_id = meta["id"]
        pdf_path = _locate_current_user_upload(request, upload_id, user)
        if not pdf_path:
            raise HTTPException(500, "Saved PDF could not be located")

        # `P21-03`. Was `splitext(original_name)[0]` — the raw multipart name,
        # so `../../evil.pdf` was titled `../../evil`, and a duplicate upload
        # was titled after whatever the first copy had been called. The title
        # and the source name are what THIS file was called by the person
        # importing it; the stored row is only the fallback.
        source_name = display_name(file.filename) or upload_display_name(meta)
        title = document_title(source_name, fallback=upload_id)
        try:
            body_text = strip_pdf_content_marker(_process_pdf(pdf_path, owner=user))
        except Exception:
            body_text = None

        is_form = False
        try:
            is_form = has_form_fields(pdf_path)
        except Exception as e:
            logger.warning(f"has_form_fields failed for {pdf_path}: {e}")

        if is_form:
            fields = extract_fields(pdf_path)
            save_field_sidecar(pdf_path, fields)
            doc_id = create_form_markdown_document(
                session_id=session_id,
                fields=fields,
                upload_id=upload_id,
                title=title,
                intro_text=body_text,
                source_name=source_name,
            )
        else:
            doc_id = create_plain_pdf_document(
                session_id=session_id,
                upload_id=upload_id,
                title=title,
                body_text=body_text,
                source_name=source_name,
            )

        if not doc_id:
            raise HTTPException(500, "Failed to create document for PDF")

        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(500, "Created document not found")
            # The PDF doc creators stamp owner from the session only; a
            # session-less library import leaves owner NULL, which the Library's
            # owner filter then hides. Stamp the requesting user so it shows.
            if not doc.owner and user:
                doc.owner = user
                db.commit()
                db.refresh(doc)
            if folder:
                _file_imported_document(db, doc, user, folder)   # `B997`
                db.commit()
                db.refresh(doc)
            return _doc_to_dict(doc)
        finally:
            db.close()

    # ---- POST /api/documents/import-office ----
    @router.post("/api/documents/import-office")
    def import_office(
        request: Request,
        file: UploadFile = File(...),
        session_id: Optional[str] = Form(None),
        folder: Optional[str] = Form(None),
    ) -> Dict[str, Any]:
        """Upload an Office/EPUB document and create the Document it extracts to.

        `B233`. `documentLibrary.js` `readFileContent` branched on
        `.xlsx/.xls/.ods` (sheets → CSV) and on `.docx` (mammoth →
        `htmlToMarkdown`) and **on nothing else**, so a `.doc` fell through to
        `FileReader.readAsText` and the library stored the OLE2 bytes of a
        legacy Word file under `language: 'markdown'`. `.odt`, `.pptx` and
        `.epub` landed the same way.

        **This is not a second extractor** (`Law 14`). `B102` put a bundled
        `.doc` OLE2/CFB reader and a bundled `.odt` reader on the server and
        `B240` made the mailbox read all seven Office formats through them, so
        the same `.doc` emailed to you already produces its prose while the same
        `.doc` dragged into the library produced binary — one file, one product,
        two answers, which is `Law 13`. This route is the wiring, not the
        reader: `save_upload` then `markitdown_runtime.convert_to_markdown`,
        which is the call `attachment_as_doc` already makes.

        Modelled on `import-pdf` directly above, down to the optional
        `session_id` (a library import is not tied to a chat) and the owner
        stamp. What is deliberately different is the refusal: a container the
        extractor finds no text in is a **422 naming the reason**
        (`office_extraction_gap`, `B162`'s skip-with-a-reason vocabulary) rather
        than an empty document, because an empty document looks like a bug in
        the file and a reason does not.
        """
        import os as _os

        from src import markitdown_runtime
        from src.auth_helpers import require_privilege

        user = require_privilege(request, "can_use_documents")
        folder = _import_folder(folder)   # `B997`, before the file is saved

        if session_id:
            db = SessionLocal()
            try:
                _get_session_or_404(db, session_id, user)
            finally:
                db.close()

        if upload_handler is None:
            raise HTTPException(500, "Upload handler not configured")

        # The extension is checked BEFORE a byte is written. `save_upload`
        # charges the rate limiter and commits the file, so a `.zip` posted here
        # must be refused at the door rather than stored and then rejected.
        incoming = file.filename or ""
        ext = _os.path.splitext(incoming.lower())[1]
        if ext not in markitdown_runtime.OFFICE_EXTS:
            raise HTTPException(
                415,
                f"{markitdown_runtime.NO_OFFICE_EXTRACTOR}: {ext or incoming}",
            )

        client_ip = request.client.host if request.client else "unknown"
        try:
            meta = upload_handler.save_upload(file, client_ip, owner=user)
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Office import save_upload failed: {e}")
            raise HTTPException(500, f"Upload failed: {e}")

        upload_id = meta["id"]
        doc_path = _locate_current_user_upload(request, upload_id, user)
        if not doc_path:
            raise HTTPException(500, "Saved document could not be located")

        # `P21-03`: the same naming as `import-pdf` above, for the same reason.
        source_name = display_name(file.filename) or upload_display_name(meta)
        title = document_title(source_name, fallback=upload_id)
        try:
            body_text = markitdown_runtime.convert_to_markdown(doc_path)
        except Exception as e:
            logger.warning(f"Office extraction failed for {doc_path}: {e}")
            body_text = None
        if not (body_text or "").strip():
            # `office_extraction_gap` separates "nothing reads this format",
            # "markitdown converts it and is not installed" and "a reader ran
            # and there is no text in here". They are not interchangeable and
            # the person acting on the message needs to know which one it is.
            raise HTTPException(
                422, markitdown_runtime.office_extraction_gap(doc_path))

        db = SessionLocal()
        try:
            doc_id = str(uuid.uuid4())
            ver_id = str(uuid.uuid4())
            # `markdown`, and it is now TRUE. `B161` moved `'.doc': 'markdown'`
            # into `CONVERTED_TO` with this row named beside it precisely
            # because the label described what SHOULD land, and this route is
            # what makes it land. `B1156` (f-import): a one-sheet workbook read
            # by the bundled reader is its CSV, a `csv` document — what the
            # Library makes of the same file.
            doc = Document(
                id=doc_id,
                session_id=session_id,
                title=title,
                language=markitdown_runtime.extracted_language(body_text),
                current_content=body_text,
                version_count=1,
                is_active=True,
                owner=user,
                source_name=source_name,
                provenance="imported",   # `B1325`: a file's text
            )
            db.add(doc)
            db.add(DocumentVersion(
                id=ver_id,
                document_id=doc_id,
                version_number=1,
                content=body_text,
                summary=f"Imported from {source_name}",
                source="user",
            ))
            _file_imported_document(db, doc, user, folder)   # `B997`
            db.commit()
            db.refresh(doc)
            try:
                from src.event_bus import fire_event
                # `P8-23` / `B602`. Which document. "When a document is created,
                # summarise it" could not be told what to summarise before this.
                fire_event("document_created", doc.owner,
                           {"document_id": doc.id, "title": doc.title})
            except Exception:
                logger.debug("document_created event dispatch failed", exc_info=True)
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.error(f"Failed to create document for office import: {e}")
            raise HTTPException(500, f"Failed to create document: {e}")
        finally:
            db.close()

    # ---- GET /api/documents/library ----
    @router.get("/api/documents/library")
    def documents_library(
        request: Request,
        search: Optional[str] = Query(None),
        language: Optional[str] = Query(None),
        sort: str = Query("recent"),
        offset: int = Query(0, ge=0),
        limit: int = Query(20, ge=1, le=50),
        archived: bool = Query(False),
        # `P21-01`. Absent: every folder, as before. `folder`: the documents
        # directly in that folder. `unfiled=true`: the ones in none. Two
        # parameters rather than `folder=""` meaning Unfiled, because an empty
        # query value and an absent one are easy to send by accident.
        folder: Optional[str] = Query(None),
        unfiled: bool = Query(False),
    ) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            from sqlalchemy import or_
            pdf_marker_cond = or_(
                Document.current_content.like('%<!-- pdf_source upload_id="%'),
                Document.current_content.like('%<!-- pdf_form_source upload_id="%'),
            )
            library_language_expr = case(
                (pdf_marker_cond, "pdf"),
                (Document.language.is_(None), "text"),
                else_=Document.language,
            )
            # Archived view shows ONLY archived docs; the default view excludes
            # them (NULL = legacy rows that predate the column = not archived).
            _arch_cond = (Document.archived == True) if archived else or_(
                Document.archived == False, Document.archived.is_(None))
            # `P21-01` — one folder, or Unfiled. A path is normalised the way
            # it was stored, so "Clients/ Acme/" finds "Clients/Acme". One
            # scope, applied to the list and (`B1219`) to its type counts.
            folder_cond = None
            if unfiled:
                folder_cond = or_(Document.folder.is_(None), Document.folder == "")
            elif folder is not None:
                from src.document_folders import FolderError, normalize_folder_path
                try:
                    wanted = normalize_folder_path(folder)
                except FolderError as e:
                    raise HTTPException(400, e.message)
                if wanted is None:
                    folder_cond = or_(Document.folder.is_(None), Document.folder == "")
                else:
                    folder_cond = Document.folder == wanted

            # Language facet counts (owner-filtered). PDF documents are stored
            # as markdown wrappers, so group by the library display language
            # instead of the raw stored language.
            lang_q = (
                db.query(library_language_expr, func.count(Document.id))
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == True).filter(_arch_cond)
            )
            lang_q = _owner_session_filter(lang_q, user)
            # `B1219`. Inside a folder the type chips counted the whole
            # library — `all (17) markdown (10)` over a folder showing none —
            # while the folder chip counts what opening it shows (`P23-06`).
            # They count the open folder now; `library_total` keeps the
            # library's own number for the "3 of 17" heading (`B1241`).
            library_total = None
            if folder_cond is not None:
                library_total = sum(int(n or 0) for _l, n in lang_q.group_by(library_language_expr).all())
                lang_q = lang_q.filter(folder_cond)
            lang_rows = lang_q.group_by(library_language_expr).all()
            languages = _aggregate_language_facets(lang_rows)
            if library_total is None:
                library_total = sum(languages.values())

            # Session count (owner-filtered)
            sc_q = (
                db.query(func.count(func.distinct(Document.session_id)))
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == True).filter(_arch_cond)
            )
            sc_q = _owner_session_filter(sc_q, user)
            session_count = sc_q.scalar()

            # Base query
            q = (
                db.query(Document, DbSession.name)
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == True).filter(_arch_cond)
            )
            q = _owner_session_filter(q, user)

            # Search filter — split on whitespace and require EACH term to
            # match (title OR content). A single `%foo bar%` LIKE only matched
            # the exact adjacent phrase, so any multi-word query with a space
            # silently returned nothing. Per-term AND makes "machine learning"
            # match docs containing both words regardless of position/order.
            #
            # `P21-04`: a term also matches the folder path, so "acme" finds
            # what is filed in Clients/Acme, and the name of the file the
            # document was made from (`P21-03`'s `source_name`), so "pdf" or a
            # word only in the file's own name finds it too.
            #
            # `B1995`: a term is matched literally. `%` and `_` in it were LIKE
            # wildcards, so "100%" also found "1000" and "_" found everything;
            # escaped as the chat search escapes them.
            if search:
                for tok in search.split():
                    term = f"%{escape_like_pattern(tok)}%"
                    q = q.filter(
                        Document.title.ilike(term, escape="\\")
                        | Document.current_content.ilike(term, escape="\\")
                        | Document.folder.ilike(term, escape="\\")
                        | Document.source_name.ilike(term, escape="\\")
                    )

            if folder_cond is not None:   # `P21-01`, scoped above
                q = q.filter(folder_cond)

            # Language filter. "pdf" is a display language derived from the
            # source marker; "markdown" excludes those wrappers.
            if language:
                if language == "text":
                    q = q.filter((Document.language == None) | (Document.language == "text"))
                elif language == "pdf":
                    q = q.filter(pdf_marker_cond)
                else:
                    q = q.filter(Document.language == language)
                    if language == "markdown":
                        q = q.filter(~pdf_marker_cond)

            # Total before pagination
            total = q.count()

            # Sorting
            if sort == "oldest":
                q = q.order_by(Document.created_at.asc())
            elif sort == "edits":
                q = q.order_by(Document.version_count.desc())
            elif sort == "alpha":
                q = q.order_by(Document.title.asc())
            else:  # recent
                q = q.order_by(Document.updated_at.desc())

            rows = q.offset(offset).limit(limit).all()

            from src.document_access import counts as share_counts
            shared_n = share_counts(db, user)
            documents = []
            for doc, session_name in rows:
                documents.append({
                    "share_count": shared_n.get(doc.id, 0),   # `B2557`
                    "id": doc.id,
                    "session_id": doc.session_id,
                    "session_name": session_name,
                    "title": doc.title,
                    # `P21-03`: the file it came from, as its owner named it.
                    "source_name": getattr(doc, "source_name", None),
                    "language": _library_language_for_document(doc),
                    "folder": doc.folder or None,   # `P21-01`
                    "preview": (doc.current_content or "")[:500],
                    "version_count": doc.version_count,
                    "created_at": (doc.created_at.isoformat() + "Z") if doc.created_at else None,
                    "updated_at": (doc.updated_at.isoformat() + "Z") if doc.updated_at else None,
                })

            return {
                "documents": documents,
                "total": total,
                "languages": languages,
                "library_total": library_total,   # `B1219`
                "session_count": session_count,
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Failed to fetch document library: {e}")
            raise HTTPException(500, f"Failed to fetch document library: {e}")
        finally:
            db.close()

    # ---- GET /api/documents/{session_id} ----
    @router.get("/api/documents/{session_id}")
    def list_documents(request: Request, session_id: str) -> List[Dict[str, Any]]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            if not user:
                raise HTTPException(403, "Authentication required")
            # v2 review HIGH-9: raise 403 explicitly when the caller
            # can't see this session, instead of returning [] which the
            # UI treats identically to "no docs" and silently masks
            # auth failures.
            _get_session_or_404(db, session_id, user)
            q = db.query(Document).filter(
                Document.session_id == session_id
            )
            if user:
                q = q.filter(or_(_owned(Document, user), Document.owner.is_(None)))
            docs = q.order_by(Document.created_at.desc()).all()
            return [_doc_to_dict(d) for d in docs]
        finally:
            db.close()

    # ---- GET /api/document/{doc_id} ----
    @router.get("/api/document/{doc_id}")
    def get_document(request: Request, doc_id: str) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            # `B2557`: its owner's, or shared with the caller.
            return _doc_for(_open_doc(db, user, doc_id), db)
        finally:
            db.close()

    # ---- PUT /api/document/{doc_id}/layout — the page (`B2558`) ----
    @router.put("/api/document/{doc_id}/layout")
    def set_document_layout(request: Request, doc_id: str, req: LayoutUpdate) -> Dict[str, Any]:
        """The paper, margins, header, footer and page numbers. Anyone who can
        edit the document sets them; a picture in a header is an upload, so
        only the owner adds one, as in the text (`check_editor_content`)."""
        user = get_current_user(request)
        db = SessionLocal()
        try:
            access = _open_doc(db, user, doc_id, "editor")
            try:
                layout = page_layout.clean(req.layout)
                locked = page_layout.clean_parts(getattr(access.doc, "locked_parts", None))
            except page_layout.LayoutError as e:
                raise HTTPException(400, str(e))
            # `B2559`. A copy of a published template keeps the parts of the
            # page that template locks, whoever edits it.
            changed = page_layout.locked_changes(page_layout.loads(access.doc.layout), layout, locked)
            if changed:
                words = {"header": "header", "footer": "footer", "layout": "paper, margins and page numbers"}
                raise HTTPException(403, "The template this document was made from keeps its "
                                         + " and ".join(words[p] for p in changed) + " as they are.")
            before = "\n".join(page_layout.regions(page_layout.loads(access.doc.layout)))
            after = "\n".join(page_layout.regions(layout))
            if access.mine:
                _reserve_document_uploads(user, after)
            else:
                from src import document_access as da
                if da.new_uploads(before, after):
                    raise HTTPException(403, f"Pictures in a shared document's header and footer are added "
                                             f"by its owner, {access.doc.owner}.")
            access.doc.layout = page_layout.dumps(layout)
            db.commit()
            db.refresh(access.doc)
            return _doc_for(access, db)
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/archive — soft-archive / restore ----
    @router.post("/api/document/{doc_id}/archive")
    def archive_document(request: Request, doc_id: str, archived: bool = Query(True)) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            doc.archived = bool(archived)
            db.commit()
            return {"ok": True, "id": doc_id, "archived": doc.archived}
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/extract-pdf-text ----
    @router.post("/api/document/{doc_id}/extract-pdf-text")
    def extract_pdf_text(request: Request, doc_id: str) -> Dict[str, Any]:
        """Re-run pypdf+VL text extraction against the PDF linked to this doc
        and merge the result into the doc's markdown content. Idempotent — the
        existing body (everything below the title heading) is replaced.

        Lets the AI see PDF contents for old docs that were imported before
        text extraction was wired, plus for scanned/image-only PDFs where the
        VL model picks up text the basic pypdf path missed."""
        import re
        from src.document_processor import _process_pdf, strip_pdf_content_marker
        from src.pdf_form_doc import find_source_upload_id

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)

            content = doc.current_content or ""
            upload_id = find_source_upload_id(content)
            if not upload_id:
                raise HTTPException(400, "Document is not a PDF — no pdf_source marker found")

            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, "Source PDF could not be located")

            try:
                body_text = strip_pdf_content_marker(_process_pdf(pdf_path, owner=user))
            except Exception as e:
                logger.error(f"extract_pdf_text failed for {pdf_path}: {e}")
                raise HTTPException(500, f"Extraction failed: {e}")

            if not body_text:
                return {"ok": True, "id": doc_id, "extracted": False, "reason": "No readable content"}

            take(db, doc, "current_content", "version_count")
            if (doc.current_content or "") != content:
                # Someone wrote in it while the PDF was read: their text stays.
                return {"ok": True, "id": doc_id, "extracted": False,
                        "reason": "The document changed while its PDF was read",
                        "document": _doc_to_dict(doc)}

            # Preserve everything up through the title (front-matter marker +
            # first H1) and replace the rest with the freshly extracted text.
            head_re = re.compile(r'^(<!--[^>]+-->\s*\n+#[^\n]*\n+)', re.MULTILINE)
            head_match = head_re.match(content)
            head = head_match.group(1) if head_match else (content.splitlines()[0] + "\n\n# " + (doc.title or "PDF") + "\n\n")
            doc.current_content = head + body_text.strip() + "\n"
            doc.version_count = (doc.version_count or 1) + 1
            db.add(DocumentVersion(
                id=str(__import__("uuid").uuid4()),
                document_id=doc_id,
                version_number=doc.version_count,
                content=doc.current_content,
                summary="PDF text re-extracted (OCR)",
                source="ocr",
            ))
            db.commit()
            return {"ok": True, "id": doc_id, "extracted": True, "chars": len(body_text)}
        finally:
            db.close()

    # ---- POST /api/documents/export-zip — bundle selected docs into a .zip ----
    @router.post("/api/documents/export-zip")
    async def documents_export_zip(request: Request):
        """Zip the selected documents (each as a text file with the right
        extension) — mirrors the gallery's bulk download-zip so multi-export
        is one file instead of a blocked flood of individual downloads."""
        user = get_current_user(request)
        try:
            data = await request.json()
        except Exception as e:
            logger.warning("Failed to parse export request body, defaulting to empty", exc_info=e)
            data = {}
        # `B1988`. Only `{"ids": [<document id>, ...]}` names documents. Any
        # other JSON reached `data.get` (`[]`, `"x"`, `5`, `null`: a 500), and
        # ids that were not a list of strings reached the query, which raised
        # on some (`5`, `"abc"`) and read others as something nobody sent
        # (`{"a": 1}` as the document `a`). The Library posts its own rows' ids.
        ids = data.get("ids") if isinstance(data, dict) else None
        if not ids:
            raise HTTPException(400, "No documents specified")
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise HTTPException(400, "ids must be a list of document ids")
        _ext = {
            "javascript": ".js", "python": ".py", "html": ".html", "css": ".css",
            "markdown": ".md", "json": ".json", "yaml": ".yml", "bash": ".sh",
            "sql": ".sql", "rust": ".rs", "go": ".go", "java": ".java", "c": ".c",
            "cpp": ".cpp", "typescript": ".ts", "ruby": ".rb", "php": ".php",
            "text": ".txt", "xml": ".xml", "toml": ".toml", "ini": ".ini",
        }

        def _db_work():
            db = SessionLocal()
            try:
                import io
                import re
                import zipfile
                from fastapi import Response
                from src.document_processor import attachment_language
                docs = db.query(Document).filter(Document.id.in_(ids)).all()
                buf = io.BytesIO()
                used = set()
                wrote = 0
                with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
                    for doc in docs:
                        try:
                            _verify_doc_owner(db, doc, user)
                        except HTTPException:
                            continue   # skip docs the user doesn't own
                        lang = doc.language or "text"
                        ext = _ext.get(lang, ".txt")
                        base = (doc.title or "document").strip() or "document"
                        base = re.sub(r"[^\w\-. ]+", "", base)[:60].strip() or doc.id
                        # `B1795`: a dot is not an extension (`Notes 11.07`,
                        # `config.local`). The title keeps its own suffix only
                        # when that names the language (`.yaml`, `.tsx`); a
                        # repeat is numbered before it, and names are unique
                        # without regard to case, as macOS and Windows unpack.
                        own_stem, own_ext = split_extension(base)
                        keeps_own = bool(own_ext) and (
                            own_ext.lower() == ext or attachment_language(base) == lang)
                        stem, suffix = (own_stem, own_ext) if keeps_own else (base, ext)
                        name = stem + suffix
                        i = 1
                        while name.casefold() in used:
                            name = f"{stem}-{i}{suffix}"
                            i += 1
                        used.add(name.casefold())
                        zf.writestr(name, doc.current_content or "")
                        wrote += 1
                if not wrote:
                    raise HTTPException(404, "No documents found")
                return Response(
                    content=buf.getvalue(),
                    media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="documents.zip"'},
                )
            finally:
                db.close()
        # `B1223`: the documents are read and zipped off the event loop.
        return await asyncio.to_thread(_db_work)

    # ---- PUT /api/document/{doc_id} — user manual edit ----
    # Coalesce window: if the last user version was saved within this many
    # seconds, update it in-place (user is still actively editing).
    # Once the gap exceeds this, the next save creates a new version.
    VERSION_COALESCE_SECONDS = 60
    # `B1949`: the label only an autosave's version carries, and the only one
    # the window above extends. An import's version, the "Saved version" a
    # person pressed Save for and a "Restored from vN" are checkpoints.
    AUTOSAVE_SUMMARY = "Manual edit"

    @router.put("/api/document/{doc_id}")
    def update_document(request: Request, doc_id: str, req: DocumentUpdate) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            # `B2557`: the owner, or an editor it is shared with.
            access = _open_doc(db, user, doc_id, "editor")
            doc = access.doc
            from src import document_access as da
            from src.design_access import AccessRefused
            take(db, doc, "current_content", "version_count")   # until the save below: two saves are one after the other
            if not da.base_is_current(doc, req.base):
                raise HTTPException(409, {"error": "document_changed", "document": _doc_for(access, db)})

            incoming_content = req.content
            from src.agent_tools.document_tools import _coerce_email_document_content, _looks_like_email_document
            is_email_doc = (
                (doc.language or "").lower() == "email"
                or _looks_like_email_document(doc.current_content or "", doc.title or "")
                or _looks_like_email_document(req.content or "", doc.title or "")
            )
            if is_email_doc:
                incoming_content = _coerce_email_document_content(doc.current_content or "", req.content)
                doc.language = "email"

            # Skip if content is identical unless the caller explicitly wants
            # a checkpoint version from the current editor state.
            if doc.current_content == incoming_content and not req.force_version:
                return _doc_for(access, db)

            if access.mine:
                _reserve_document_uploads(user, incoming_content)
                _assert_pdf_marker_upload_owned(request, incoming_content, user, upload_handler)
            else:
                try:
                    da.check_editor_content(access, incoming_content)
                except AccessRefused as e:
                    raise HTTPException(e.status, e.sentence)
            author_id = account_id_of(user)

            # Check if we can coalesce with the latest version
            latest_ver = db.query(DocumentVersion).filter(
                DocumentVersion.document_id == doc_id,
            ).order_by(DocumentVersion.version_number.desc()).first()

            now = datetime.now(timezone.utc)
            coalesced = False
            if (latest_ver and latest_ver.source == "user"
                    and latest_ver.summary == AUTOSAVE_SUMMARY and not req.force_version
                    and da.may_coalesce(latest_ver, author_id)):
                ver_time = latest_ver.created_at
                if ver_time.tzinfo is None:
                    ver_time = ver_time.replace(tzinfo=timezone.utc)
                age = (now - ver_time).total_seconds()
                if age < VERSION_COALESCE_SECONDS:
                    # Update the existing version in-place
                    latest_ver.content = incoming_content
                    latest_ver.created_at = now
                    if req.summary:
                        latest_ver.summary = req.summary
                    coalesced = True

            if not coalesced:
                new_ver = doc.version_count + 1
                ver = DocumentVersion(
                    id=str(uuid.uuid4()),
                    document_id=doc_id,
                    version_number=new_ver,
                    content=incoming_content,
                    # `B1949`: a forced save is a checkpoint, so one that names
                    # nothing is not given the autosave's label.
                    summary=req.summary or ("Saved version" if req.force_version else AUTOSAVE_SUMMARY),
                    source="user",
                    author_id=author_id,
                )
                doc.version_count = new_ver
                db.add(ver)

            moved = doc.current_content != incoming_content
            doc.current_content = incoming_content
            db.commit()
            db.refresh(doc)
            if moved:
                # `B1862`. After the commit, and only when the text moved (a
                # checkpoint of the same text is a version, not an edit); once
                # a minute per document however often the editor saves.
                _document_updated(doc)
            return _doc_for(access, db)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, f"Failed to update document: {e}")
        finally:
            db.close()

    # ---- PATCH /api/document/{doc_id} — metadata only ----
    @router.patch("/api/document/{doc_id}")
    def patch_document(request: Request, doc_id: str, req: DocumentPatch) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            # `B1862`. A new name or language is an edit of the document;
            # linking it to a chat (or closing its tab) is not.
            edited = ((req.title is not None and req.title != doc.title)
                      or (req.language is not None and req.language != doc.language))
            if req.title is not None:
                doc.title = req.title
            if req.language is not None:
                doc.language = req.language
            if req.session_id is not None:
                # Empty string = unlink from session
                if req.session_id:
                    _get_session_or_404(db, req.session_id, user)
                doc.session_id = req.session_id if req.session_id else None
                if not req.session_id:
                    # Tab closed / doc detached from its session — drop the
                    # in-memory active-doc pointer so the last-resort injection
                    # path doesn't re-surface this doc in a later chat (#1160).
                    try:
                        from src.agent_tools.document_tools import clear_active_document
                        clear_active_document(doc_id)
                    except Exception as e:
                        logger.warning("Failed to clear active document %r on detach", doc_id, exc_info=e)
            db.commit()
            db.refresh(doc)
            if edited:
                _document_updated(doc)   # `B1862`
            return _doc_to_dict(doc)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, str(e))
        finally:
            db.close()

    # ---- DELETE /api/document/{doc_id} — soft delete ----
    @router.delete("/api/document/{doc_id}")
    def delete_document(request: Request, doc_id: str) -> Dict[str, str]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            doc.is_active = False
            # `B2557`: a deleted document is shared with no one.
            from src.document_access import gone
            gone(db, doc, user)
            # Closed/deleted — drop the in-memory active-doc pointer so it isn't
            # re-injected into a later, unrelated chat (#1160).
            try:
                from src.agent_tools.document_tools import clear_active_document
                clear_active_document(doc_id)
            except Exception:
                pass
            db.commit()
            return {"status": "deleted", "id": doc_id}
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, str(e))
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/versions ----
    @router.get("/api/document/{doc_id}/versions")
    def list_versions(request: Request, doc_id: str) -> List[Dict[str, Any]]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            # `B2557`: anyone the document reaches reads its versions.
            _open_doc(db, user, doc_id)
            versions = db.query(DocumentVersion).filter(
                DocumentVersion.document_id == doc_id
            ).order_by(DocumentVersion.version_number.desc()).all()
            from src.document_access import version_author
            return [{
                "id": v.id,
                "version_number": v.version_number,
                "content": v.content,
                "summary": v.summary,
                "source": v.source,
                "created_at": v.created_at.isoformat() if v.created_at else None,
                "author": version_author(v),
            } for v in versions]
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/version/{num} ----
    @router.get("/api/document/{doc_id}/version/{num}")
    def get_version(request: Request, doc_id: str, num: int) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            _open_doc(db, user, doc_id)   # `B2557`
            ver = db.query(DocumentVersion).filter(
                DocumentVersion.document_id == doc_id,
                DocumentVersion.version_number == num,
            ).first()
            if not ver:
                raise HTTPException(404, "Version not found")
            return _version_to_dict(ver)
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/restore/{num} ----
    @router.post("/api/document/{doc_id}/restore/{num}")
    def restore_version(request: Request, doc_id: str, num: int) -> Dict[str, Any]:
        user = get_current_user(request)
        db = SessionLocal()
        try:
            # `B2557`: the owner, or an editor.
            access = _open_doc(db, user, doc_id, "editor")
            doc = access.doc

            old_ver = db.query(DocumentVersion).filter(
                DocumentVersion.document_id == doc_id,
                DocumentVersion.version_number == num,
            ).first()
            if not old_ver:
                raise HTTPException(404, "Version not found")

            take(db, doc, "current_content", "version_count")
            new_ver_num = doc.version_count + 1
            ver = DocumentVersion(
                id=str(uuid.uuid4()),
                document_id=doc_id,
                version_number=new_ver_num,
                content=old_ver.content,
                summary=f"Restored from v{num}",
                source="user",
                author_id=account_id_of(user),
            )
            moved = doc.current_content != old_ver.content
            doc.current_content = old_ver.content
            doc.version_count = new_ver_num
            db.add(ver)
            db.commit()
            db.refresh(doc)
            if moved:
                _document_updated(doc)   # `B1862`: a restore that changes the text
            return _doc_for(access, db)
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            raise HTTPException(500, str(e))
        finally:
            db.close()

    # ---- POST /api/documents/tidy — clean up broken/empty documents ----
    @router.post("/api/documents/tidy")
    def tidy_documents(request: Request) -> Dict[str, Any]:
        """Fix empty titles and remove broken/empty documents (user's docs only)."""
        user = get_current_user(request)
        db = SessionLocal()
        try:
            q = (
                db.query(Document)
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == True)
                .filter((Document.archived == False) | (Document.archived.is_(None)))
            )
            q = _owner_session_filter(q, user)
            docs = q.all()
            fixed_titles = 0
            deleted = 0

            # The junk words are the scheduled tidy's (src/document_actions.py),
            # but this deletes for good on one click, so a title is never enough
            # here (`B1948`): what holds text, now or in a saved version, stays.
            # The scheduled proposal keeps its title rule because it lists each
            # reason and asks first (`B1006`).
            import re as _re
            from src.document_actions import _JUNK_TITLES, has_saved_text, is_mail_draft

            to_delete = []
            now = datetime.now(timezone.utc)
            for doc in docs:
                created = doc.created_at
                if created and created.tzinfo is None:
                    created = created.replace(tzinfo=timezone.utc)

                # Skip freshly created documents to avoid deleting them while the user is actively editing
                if created and (now - created).total_seconds() < 900:  # 15 minutes
                    continue

                content = (doc.current_content or "").strip()
                title_raw = (doc.title or "").strip()
                title = title_raw.lower()
                is_fresh_empty = (
                    not content
                    and created is not None
                    and (now - created).total_seconds() < 1800
                )
                if is_fresh_empty:
                    continue

                # Strip markdown noise to get a "real" character count
                stripped = _re.sub(r"^#{1,6}\s+", "", content, flags=_re.MULTILINE)
                stripped = _re.sub(r"[*_`>\-=]+", "", stripped)
                stripped = _re.sub(r"\s+", " ", stripped).strip()
                real_len = len(stripped)

                # Detect email-scaffold stubs: "To: \nSubject: \n---\n" style
                # bodies with nothing typed in. Stub = every meaningful line
                # is a header label (To:/From:/Subject:/...) with no real
                # value (blank, "empty", "(empty)", "-", "none", "n/a").
                _is_email_stub = False
                _HEADER_RE = _re.compile(r"^(to|from|cc|bcc|subject|reply-to):\s*(.*)$", _re.I)
                _PLACEHOLDER_VALS = {"", "empty", "(empty)", "-", "—", "none", "n/a", "na", "tbd"}
                if title in ("new email", "new mail", "new message") or doc.language == "email":
                    body_lines = [ln.strip() for ln in content.split("\n")
                                  if ln.strip() and ln.strip() != "---"]
                    def _is_filler(ln):
                        m = _HEADER_RE.match(ln)
                        if not m:
                            return False
                        val = (m.group(2) or "").strip().lower()
                        return val in _PLACEHOLDER_VALS
                    has_real_body = any(not _is_filler(ln) for ln in body_lines)
                    if body_lines and not has_real_body:
                        _is_email_stub = True

                # Hard-delete obviously empty / junk documents. `B1948`: an
                # empty page whose saved versions hold text is not empty — the
                # delete would take those versions with it.
                if (not content or content in ("", "# Untitled")) and not has_saved_text(doc):
                    to_delete.append(doc); deleted += 1; continue
                if _is_email_stub:
                    to_delete.append(doc); deleted += 1; continue
                # `P23-08` (DOCS-M-3): a draft's title is "New Email" or the
                # mail's subject by construction — never a reason to delete
                # one somebody typed into (`document_actions.is_mail_draft`).
                # `B1948`: nor is any title a reason to delete what holds text.
                if title in _JUNK_TITLES and not is_mail_draft(doc) and not has_saved_text(doc):
                    to_delete.append(doc); deleted += 1; continue

                # Fix empty or placeholder titles on survivors
                if not title_raw or title_raw == "Untitled":
                    new_title = _derive_title(content)
                    if new_title and new_title != "Untitled":
                        doc.title = new_title
                        fixed_titles += 1

            for doc in to_delete:
                db.delete(doc)

            # Also clean up inactive empty docs from previous soft-deletes
            inactive_q = (
                db.query(Document)
                .outerjoin(DbSession, Document.session_id == DbSession.id)
                .filter(Document.is_active == False)
                .filter((Document.current_content == None) | (Document.current_content == ""))
            )
            inactive_q = _owner_session_filter(inactive_q, user)
            inactive_docs = inactive_q.all()
            for doc in inactive_docs:
                db.delete(doc)
            deleted += len(inactive_docs)

            db.commit()
            return {
                "fixed_titles": fixed_titles,
                "deleted": deleted,
                "message": f"Fixed {fixed_titles} title{'s' if fixed_titles != 1 else ''}, removed {deleted} empty document{'s' if deleted != 1 else ''}",
            }
        except Exception as e:
            db.rollback()
            logger.error(f"Document tidy failed: {e}")
            raise HTTPException(500, f"Tidy failed: {e}")
        finally:
            db.close()

    # ---- POST /api/documents/ai-tidy — AI-powered cleanup of junk/test documents ----
    @router.post("/api/documents/ai-tidy")
    async def ai_tidy_documents(request: Request) -> Dict[str, Any]:
        """Use AI to judge if documents are junk/test/accidental, then delete them.
        Caches verdicts so previously-reviewed docs are skipped."""
        from src.task_endpoint import resolve_task_endpoint
        from src.endpoint_resolver import resolve_endpoint
        from src.llm_core import llm_call_async
        from src.document_actions import is_mail_draft, write_tidy_verdict

        user = get_current_user(request)
        # `B1588`: it reads the endpoint table — on a worker thread, as the
        # fallback below already was.
        url, model, headers = await asyncio.to_thread(resolve_task_endpoint, owner=user or None)
        if not url or not model:
            # Fall back to default endpoint
            url, model, headers = await asyncio.to_thread(resolve_endpoint, "default", owner=user or None)
        if not url or not model:
            raise HTTPException(500, "No endpoint configured for AI tidy")

        # `B1223`: the library is read, and the verdicts written, off the event
        # loop, each in a session of its own — no session is held open across
        # the model's answer (up to 30 s) as it was.
        def _read_batch():
            db = SessionLocal()
            try:
                q = (
                    db.query(Document)
                    .outerjoin(DbSession, Document.session_id == DbSession.id)
                    .filter(Document.is_active == True)
                    .filter((Document.archived == False) | (Document.archived.is_(None)))
                )
                q = _owner_session_filter(q, user)
                docs = q.all()
                # Only review docs that haven't been reviewed yet. `P23-08`
                # (DOCS-M-3): never a mail draft — a model reading a short reply
                # would call it junk, and this pass deletes what it calls junk.
                # `B1948`: nor one made in the last 15 minutes, which the
                # dialog promises and the rules pass already leaves alone.
                now = datetime.now(timezone.utc)

                def _fresh(d):
                    created = d.created_at
                    if created and created.tzinfo is None:
                        created = created.replace(tzinfo=timezone.utc)
                    return bool(created) and (now - created).total_seconds() < 900

                to_review = [d for d in docs
                             if not d.tidy_verdict and not is_mail_draft(d) and not _fresh(d)]
                # Build a batch prompt — review up to 30 at a time
                batch = [(d.id, d.title, d.language, (d.current_content or "")[:300].strip())
                         for d in to_review[:30]]
                return batch, len(to_review)
            finally:
                db.close()

        def _write_verdicts(batch, verdicts):
            db = SessionLocal()
            try:
                by_id = {d.id: d for d in db.query(Document).filter(Document.id.in_([b[0] for b in batch])).all()}
                deleted = 0
                reviewed = 0
                for i, (doc_id, _t, _l, _p) in enumerate(batch):
                    if i >= len(verdicts):
                        break
                    doc = by_id.get(doc_id)
                    if doc is None:
                        continue   # gone since it was read
                    verdict = str(verdicts[i] or "").lower().strip()
                    if verdict == "junk":
                        doc.tidy_verdict = "junk"
                        db.delete(doc)
                        deleted += 1
                    else:
                        # `B1035`: a review is not an edit — the verdict is written
                        # without moving `updated_at`, by the one writer both
                        # tidies' verdicts share.
                        write_tidy_verdict(db, doc, "keep")
                    reviewed += 1
                db.commit()
                return deleted, reviewed
            except Exception:
                db.rollback()
                raise
            finally:
                db.close()

        try:
            batch, to_review_count = await asyncio.to_thread(_read_batch)
            if not batch:
                return {"deleted": 0, "reviewed": 0, "message": "All documents already reviewed"}

            doc_list = []
            for i, (_id, title, language, preview) in enumerate(batch):
                doc_list.append(f"[{i}] title=\"{title}\" lang={language or 'text'} content_preview=\"{preview}\"")

            prompt = (
                "You are a document library cleaner. For each document below, decide if it is JUNK "
                "(test, accidental, placeholder, empty-ish, tool-test, throwaway) or KEEP (real content worth saving).\n\n"
                "Respond with ONLY a JSON array of verdicts, one per document, like: [\"junk\",\"keep\",\"junk\",...]\n"
                "No explanation, no markdown, just the JSON array.\n\n"
                + "\n".join(doc_list)
            )

            response = await llm_call_async(
                url, model,
                [{"role": "system", "content": "You classify documents as junk or keep. Respond only with a JSON array."},
                 {"role": "user", "content": prompt}],
                temperature=0.1,
                max_tokens=200,
                headers=headers,
                timeout=30,
            )

            # Parse verdicts
            import re
            match = re.search(r'\[.*?\]', response, re.DOTALL)
            if not match:
                raise HTTPException(500, "AI returned invalid response")

            import json as _json
            verdicts = _json.loads(match.group())
            # `B1948`: verdicts are applied by position, so an answer that
            # skipped one gave each later document its neighbour's verdict and
            # deleted the wrong one. A count that is off changes nothing.
            if len(verdicts) != len(batch):
                raise HTTPException(500, f"AI returned {len(verdicts)} verdicts for "
                                         f"{len(batch)} documents, so nothing was changed")

            deleted, reviewed = await asyncio.to_thread(_write_verdicts, batch, verdicts)
            return {
                "deleted": deleted,
                "reviewed": reviewed,
                "remaining": to_review_count - len(batch),
                "message": f"Reviewed {reviewed}, removed {deleted} junk document{'s' if deleted != 1 else ''}",
            }
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"AI tidy failed: {e}")
            raise HTTPException(500, f"AI tidy failed: {e}")

    # ---- POST /api/document/{doc_id}/export-pdf/preview ----
    @router.post("/api/document/{doc_id}/export-pdf/preview")
    def export_pdf_preview(doc_id: str, request: Request) -> Dict[str, Any]:
        """Return the field-value mapping that would be written to the PDF.

        Frontend shows this in a confirmation modal so the user can spot/fix
        any wrong values before triggering the actual download.
        """
        from src.pdf_form_doc import find_source_upload_id, parse_markdown_to_values, load_field_sidecar

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)

            upload_id = find_source_upload_id(doc.current_content or "")
            if not upload_id:
                raise HTTPException(400, "Document is not linked to a source PDF")

            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, f"Source PDF {upload_id} not found in uploads")

            fields = load_field_sidecar(pdf_path)
            if not fields:
                raise HTTPException(404, "Field schema sidecar missing for source PDF")

            values = parse_markdown_to_values(doc.current_content or "")
            field_meta = {f["name"]: f for f in fields}

            preview = []
            for name, current in values.items():
                meta = field_meta.get(name)
                if not meta:
                    continue
                preview.append({
                    "name": name,
                    "label": meta.get("label") or name,
                    "type": meta.get("type"),
                    "options": meta.get("options") or [],
                    "page": meta.get("page"),
                    "value": current,
                })

            unknown = [
                name for name in values
                if name not in field_meta
            ]
            return {
                "doc_id": doc_id,
                "upload_id": upload_id,
                "fields": preview,
                "unknown_fields": unknown,
                "total": len(fields),
                "filled": sum(1 for p in preview if p["value"] not in ("", False, None)),
            }
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/render-pages ----
    @router.get("/api/document/{doc_id}/render-pages")
    def render_pages(doc_id: str, request: Request) -> Dict[str, Any]:
        """Return per-page metadata for the interactive PDF view.

        Each page entry has its rendered-image dimensions (matching what
        /page/{n}.png returns at the same DPI) plus the list of form fields
        on that page with their rects translated to image-pixel coordinates.
        Frontend overlays HTML form controls at those positions.
        """
        from src.pdf_form_doc import find_source_upload_id, parse_markdown_to_values, load_field_sidecar

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            upload_id = find_source_upload_id(doc.current_content or "")
            if not upload_id:
                raise HTTPException(400, "Document is not linked to a source PDF")
            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, f"Source PDF {upload_id} not found")

            fitz = _load_pdf_viewer_fitz()
            schema = load_field_sidecar(pdf_path) or []
            values = parse_markdown_to_values(doc.current_content or "")

            # Group fields by page
            by_page: Dict[int, list] = {}
            for f in schema:
                by_page.setdefault(f["page"], []).append(f)

            scale = _PDF_RENDER_SCALE
            pdf_doc = fitz.open(pdf_path)
            try:
                pages_out = []
                for page_index in range(pdf_doc.page_count):
                    page = pdf_doc[page_index]
                    page_no = page_index + 1
                    pw, ph = page.rect.width, page.rect.height
                    img_w = int(pw * scale)
                    img_h = int(ph * scale)
                    fields_out = []
                    for f in by_page.get(page_no, []):
                        x0, y0, x1, y1 = f["rect"]
                        fields_out.append({
                            "name": f["name"],
                            "type": f["type"],
                            "label": f.get("label") or "",
                            "options": f.get("options") or [],
                            "value": values.get(f["name"], f.get("value", "")),
                            "rect_px": [
                                int(x0 * scale), int(y0 * scale),
                                int(x1 * scale), int(y1 * scale),
                            ],
                        })
                    pages_out.append({
                        "page": page_no,
                        "width": img_w,
                        "height": img_h,
                        "fields": fields_out,
                    })
                return {"doc_id": doc_id, "scale": scale, "pages": pages_out}
            finally:
                pdf_doc.close()
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/page/{n}.png ----
    @router.get("/api/document/{doc_id}/page/{page_no}.png")
    def render_page_png(doc_id: str, page_no: int, request: Request):
        """Render one page of the source PDF as a PNG (no values stamped — the
        frontend overlays HTML form inputs on top)."""
        from fastapi.responses import Response
        from src.pdf_form_doc import find_source_upload_id

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            upload_id = find_source_upload_id(doc.current_content or "")
            if not upload_id:
                raise HTTPException(400, "Document is not linked to a source PDF")
            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, "Source PDF not found")
        finally:
            db.close()

        fitz = _load_pdf_viewer_fitz()
        pdf_doc = fitz.open(pdf_path)
        try:
            if page_no < 1 or page_no > pdf_doc.page_count:
                raise HTTPException(404, "Page out of range")
            page = pdf_doc[page_no - 1]
            mat = fitz.Matrix(_PDF_RENDER_SCALE, _PDF_RENDER_SCALE)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            png_bytes = pix.tobytes("png")
            return Response(
                content=png_bytes,
                media_type="image/png",
                # `private`: a page of someone's document, for their browser alone.
                headers={"Cache-Control": "private, max-age=3600"},
            )
        finally:
            pdf_doc.close()

    # ---- POST /api/document/{doc_id}/merge — `B2592` ----
    @router.post("/api/document/{doc_id}/merge")
    async def merge_document_text(doc_id: str, request: Request) -> Dict[str, Any]:
        """A model saved the document while the writer was typing: their
        typing merged onto what it saved, so neither is lost.

        Body: `base` (the text the editor last had from the server), `ours`
        (the editor's text now, with the typing) and `theirs` (what was just
        saved). Answers `text`: `theirs` with the typing made since `base`
        brought into it — the merge the Code window's live editor makes for
        an agent's write beside a person's (`code_claims.merge_onto`,
        `code_live.merge3`). Nothing is saved; the editor's next save is.
        """
        from src.code_claims import READ_MAX_BYTES, merge_onto
        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Send the request as JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "Send the request as JSON")
        texts = [body.get(k) for k in ("base", "ours", "theirs")]
        if not all(isinstance(t, str) for t in texts):
            raise HTTPException(400, "base, ours and theirs are required")
        if any(len(t.encode("utf-8", "replace")) > READ_MAX_BYTES for t in texts):
            raise HTTPException(413, "That document is too long to merge here")
        user = get_current_user(request)

        def _check():
            db = SessionLocal()
            try:
                doc = db.query(Document).filter(Document.id == doc_id).first()
                if not doc:
                    raise HTTPException(404, "Document not found")
                _verify_doc_owner(db, doc, user)
            finally:
                db.close()
        await asyncio.to_thread(_check)
        base, ours, theirs = texts
        text = await asyncio.to_thread(merge_onto, base, theirs, ours)
        return {"text": text}

    # ---- POST /api/document/{doc_id}/ai-fill-annotations ----
    # ---- POST /api/document/{doc_id}/assist — `B2482` ----
    @router.post("/api/document/{doc_id}/assist")
    async def assist_document(doc_id: str, request: Request) -> Dict[str, Any]:
        """The editor's writing assistant: rewrite, shorten, translate or
        continue the writer's text, and hand the change back for review.

        Body: `action` (see `src.document_assist.ACTIONS`), `text` (the
        document as it stands in the editor), `start` and `end` (the
        selection), and `instruction`, `tone` or `language` where the action
        takes one. Answers `replacement` (the new words) and `proposed` (the
        whole document with them in place). Nothing is saved: the editor shows
        `proposed` in its diff review, and the writer accepts or rejects it.
        """
        from src import document_assist as da
        from src.task_endpoint import resolve_task_endpoint
        from src.endpoint_resolver import resolve_endpoint
        from src.llm_core import llm_call_async

        try:
            body = await request.json()
        except Exception:
            raise HTTPException(400, "Send the request as JSON")
        if not isinstance(body, dict):
            raise HTTPException(400, "Send the request as JSON")
        user = get_current_user(request)

        # The model the writer is already talking to: the document's own
        # chat's, so the assistant beside the page is the same one as in the
        # chat. Without one, their default chat model, then the task model.
        def _doc_and_route():
            db = SessionLocal()
            try:
                doc = db.query(Document).filter(Document.id == doc_id).first()
                if not doc:
                    raise HTTPException(404, "Document not found")
                _verify_doc_owner(db, doc, user)
                route = None
                if doc.session_id:
                    sess = db.query(DbSession).filter(DbSession.id == doc.session_id).first()
                    if (sess and sess.endpoint_url and sess.model
                            and (not user or getattr(sess, "owner", None) == user)):
                        route = (sess.endpoint_url, sess.model, sess.headers)
                return doc.title or "", route
            finally:
                db.close()
        title, route = await asyncio.to_thread(_doc_and_route)

        action = str(body.get("action") or "").strip()
        text = body.get("text")
        if not isinstance(text, str):
            raise HTTPException(400, "text is required")
        try:
            start, end = da.validate_span(text, body.get("start"), body.get("end"))
            selection = text[start:end]
            messages = da.build_messages(
                action, selection=selection, before=text[:start], after=text[end:],
                instruction=str(body.get("instruction") or ""), tone=str(body.get("tone") or ""),
                language=str(body.get("language") or ""), title=title,
            )
        except da.AssistError as e:
            raise HTTPException(400, str(e))

        url = model = headers = None
        if route:
            url, model, headers = route[0], route[1], da.headers_dict(route[2])
        if not url or not model:
            url, model, headers = await asyncio.to_thread(resolve_endpoint, "default", owner=user or None)
        if not url or not model:
            url, model, headers = await asyncio.to_thread(resolve_task_endpoint, owner=user or None)
        if not url or not model:
            raise HTTPException(503, "No model is set up to write with. Add one in Settings, then try again.")

        try:
            reply = await llm_call_async(
                url, model, messages,
                temperature=0.2 if action in ("fix", "translate") else 0.6,
                max_tokens=da.max_tokens_for(action, selection),
                headers=headers,
                timeout=120,
            )
        except HTTPException:
            raise
        except Exception as e:
            logger.warning(f"Document assist failed: {type(e).__name__}: {e}")
            raise HTTPException(502, f"The model ({model}) did not answer. Check that it is running, then try again.")
        try:
            replacement = da.clean_reply(reply, selection=selection, action=action)
        except da.AssistError as e:
            raise HTTPException(502, str(e))
        return {
            "action": action,
            "start": start,
            "end": end,
            "replacement": replacement,
            "proposed": da.splice(text, start, end, replacement, action=action),
            "model": model,
        }

    @router.post("/api/document/{doc_id}/ai-fill-annotations")
    async def ai_fill_annotations(doc_id: str, request: Request) -> Dict[str, Any]:
        """Ask a vision-capable LLM to locate fillable areas on a flat PDF and
        propose annotation values for each, given a free-form user instruction.

        Returns a list of annotations: [{page, x, y, w, h, value}] where x/y/w/h
        are page-percentages (0–100) — same coordinate system as the freeform
        annotations the frontend already renders.
        """
        import base64
        import json
        import fitz
        from src.pdf_form_doc import find_source_upload_id
        from src.document_processor import _resolve_vl_model, _load_vl_settings
        from src.llm_core import llm_call_async

        body = await request.json() if request.headers.get("content-type", "").startswith("application/json") else {}
        instruction = (body or {}).get("instruction", "").strip()
        if not instruction:
            raise HTTPException(400, "instruction is required")

        user = get_current_user(request)

        def _db_work():
            db = SessionLocal()
            try:
                doc = db.query(Document).filter(Document.id == doc_id).first()
                if not doc:
                    raise HTTPException(404, "Document not found")
                _verify_doc_owner(db, doc, user)
                upload_id = find_source_upload_id(doc.current_content or "")
                if not upload_id:
                    raise HTTPException(400, "Document is not linked to a source PDF")
                pdf_path = _locate_current_user_upload(request, upload_id, user)
                if not pdf_path:
                    raise HTTPException(404, "Source PDF not found")
            finally:
                db.close()
            return pdf_path
        # `B1223`: the document is read off the event loop.
        pdf_path = await asyncio.to_thread(_db_work)

        # Resolve VL model (admin-configured or auto-detected vision-capable)
        settings = _load_vl_settings()
        vl_model = settings.get("vision_model", "")
        try:
            url, model_id, headers = await asyncio.to_thread(   # `B1588`: off the loop
                _resolve_vl_model, vl_model, owner=user)
        except Exception as e:
            raise HTTPException(503, f"No vision model available: {e}")

        system_prompt = (
            "You analyze rendered PDF page images and propose values to fill in. "
            "For each blank line, box, underscore, or labeled space on the page that "
            "should be filled given the user's instruction, output one annotation. "
            "Coordinates are percentages (0-100) of the page width/height with the "
            "origin at top-left. Width/height should match the visible blank box. "
            "Return ONLY a JSON array, no prose, no markdown fences. Each entry: "
            '{"x": number, "y": number, "w": number, "h": number, "value": string}. '
            "If a region should not be filled, omit it. If nothing should be filled, "
            "return []."
        )

        all_annotations = []
        pdf_doc = fitz.open(pdf_path)
        try:
            for page_index in range(pdf_doc.page_count):
                page = pdf_doc[page_index]
                mat = fitz.Matrix(_PDF_RENDER_SCALE, _PDF_RENDER_SCALE)
                pix = page.get_pixmap(matrix=mat, alpha=False)
                png_bytes = pix.tobytes("png")
                b64 = base64.b64encode(png_bytes).decode("ascii")

                messages = [
                    {"role": "system", "content": system_prompt},
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "text",
                                "text": (
                                    f"User instruction:\n{instruction}\n\n"
                                    f"This is page {page_index + 1} of {pdf_doc.page_count}. "
                                    "Return JSON array of annotations to add to this page."
                                ),
                            },
                            {
                                "type": "image_url",
                                "image_url": {"url": f"data:image/png;base64,{b64}"},
                            },
                        ],
                    },
                ]
                try:
                    raw = await llm_call_async(
                        url, model_id, messages,
                        temperature=0.1, max_tokens=2000, headers=headers,
                    )
                except Exception as e:
                    logger.error(f"VL call failed on page {page_index + 1}: {e}")
                    continue

                raw = (raw or "").strip()
                if raw.startswith("```"):
                    raw = raw.split("\n", 1)[-1].rsplit("```", 1)[0].strip()
                try:
                    parsed = json.loads(raw)
                except Exception:
                    logger.warning(f"AI fill: page {page_index + 1} returned non-JSON: {raw[:200]}")
                    continue
                if not isinstance(parsed, list):
                    continue
                for item in parsed:
                    if not isinstance(item, dict):
                        continue
                    try:
                        x = float(item.get("x", 0))
                        y = float(item.get("y", 0))
                        w = float(item.get("w", 0))
                        h = float(item.get("h", 0))
                        value = str(item.get("value", "") or "")
                    except Exception:
                        continue
                    # Clamp + reject zero-size entries
                    if w <= 0.5 or h <= 0.3:
                        continue
                    x = max(0.0, min(99.0, x))
                    y = max(0.0, min(99.0, y))
                    w = max(0.5, min(100.0 - x, w))
                    h = max(0.3, min(100.0 - y, h))
                    if not value.strip():
                        continue
                    all_annotations.append({
                        "page": page_index + 1,
                        "x": round(x, 2),
                        "y": round(y, 2),
                        "w": round(w, 2),
                        "h": round(h, 2),
                        "value": value,
                    })
        finally:
            pdf_doc.close()

        return {"annotations": all_annotations}

    # ---- GET /api/document/{doc_id}/render-pdf ----
    @router.get("/api/document/{doc_id}/render-pdf")
    def render_pdf(doc_id: str, request: Request):
        """Inline PDF preview filled with the current markdown values.

        Same plumbing as the export route, but no signature stamping and
        served inline (Content-Disposition: inline) so the browser can
        embed it in an iframe. Cache-busted by the caller via query string.
        """
        import base64
        import os
        import tempfile
        from fastapi.responses import FileResponse
        from starlette.background import BackgroundTask
        from src.pdf_form_doc import find_source_upload_id, parse_markdown_to_values, parse_markdown_annotations
        from src.pdf_forms import fill_fields, stamp_annotations
        from core.database import Signature

        # Track temp files for this request so they get unlinked AFTER
        # the response is fully sent (BackgroundTask runs post-send).
        _to_unlink: list[str] = []
        def _cleanup_temps():
            for _p in _to_unlink:
                try:
                    os.unlink(_p)
                except FileNotFoundError:
                    pass
                except Exception as _e:
                    logger.warning(f"Could not unlink temp PDF {_p}: {_e}")

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)
            upload_id = find_source_upload_id(doc.current_content or "")
            if not upload_id:
                raise HTTPException(400, "Document is not linked to a source PDF")
            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, f"Source PDF {upload_id} not found")

            # Fail fast with a clear 503 if the optional PyMuPDF dependency
            # is missing — fill_fields/stamp_annotations will otherwise
            # raise RuntimeError deep inside and bubble out as a 500.
            # Mirrors the convention in _load_pdf_viewer_fitz above.
            _load_pdf_viewer_fitz()

            values = parse_markdown_to_values(doc.current_content or "")
            out_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
            _to_unlink.append(out_path)
            try:
                fill_fields(pdf_path, out_path, values)
            except Exception as e:
                logger.error(f"render_pdf fill_fields failed for {doc_id}: {e}")
                _cleanup_temps()
                raise HTTPException(500, f"PDF render failed: {e}")

            annotations = parse_markdown_annotations(doc.current_content or "")
            if annotations:
                ann_sig_ids = [
                    a["value"][len("signature:"):].strip()
                    for a in annotations
                    if a.get("kind") == "signature"
                    and isinstance(a.get("value"), str)
                    and a["value"].startswith("signature:")
                ]
                ann_signature_pngs: dict[str, bytes] = {}
                if ann_sig_ids:
                    # SECURITY: filter by owner so a caller can't reference
                    # someone else's signature ID from doc markdown and have
                    # it stamped/exported.
                    _sig_q = db.query(Signature).filter(Signature.id.in_(ann_sig_ids))
                    if user:
                        _sig_q = _sig_q.filter(Signature.owner == user)
                    sig_rows = _sig_q.all()
                    for s in sig_rows:
                        try:
                            ann_signature_pngs[s.id] = base64.b64decode(s.data_png)
                        except Exception as e:
                            logger.warning(f"Bad annotation signature data for {s.id}: {e}")
                annotated_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
                _to_unlink.append(annotated_path)
                try:
                    stamp_annotations(out_path, annotated_path, annotations, ann_signature_pngs)
                    out_path = annotated_path
                except Exception as e:
                    logger.error(f"stamp_annotations (render) failed for {doc_id}: {e}")

            return FileResponse(
                out_path,
                media_type="application/pdf",
                headers={"Content-Disposition": "inline"},
                background=BackgroundTask(_cleanup_temps),
            )
        finally:
            db.close()

    # ---- GET /api/document/{doc_id}/export-pdf ----
    @router.get("/api/document/{doc_id}/export-pdf")
    def export_pdf(doc_id: str, request: Request):
        """Stream the filled PDF for download.

        Reads field values and signature selections from the markdown — there
        is no separate confirmation step. Signature fields contain their
        chosen signature ID encoded as `signature:<id>` in the value.
        """
        import base64
        import os
        import tempfile
        from fastapi.responses import FileResponse
        from starlette.background import BackgroundTask
        from src.pdf_form_doc import find_source_upload_id, parse_markdown_to_values, load_field_sidecar, parse_markdown_annotations
        from src.pdf_forms import fill_fields, stamp_signatures, stamp_annotations
        from core.database import Signature

        _to_unlink: list[str] = []
        def _cleanup_temps():
            for _p in _to_unlink:
                try:
                    os.unlink(_p)
                except FileNotFoundError:
                    pass
                except Exception as _e:
                    logger.warning(f"Could not unlink temp PDF {_p}: {_e}")

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)

            upload_id = find_source_upload_id(doc.current_content or "")
            if not upload_id:
                raise HTTPException(400, "Document is not linked to a source PDF")

            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, f"Source PDF {upload_id} not found in uploads")

            schema = load_field_sidecar(pdf_path) or []
            sig_field_names = {f["name"] for f in schema if f.get("type") == "signature"}

            all_values = parse_markdown_to_values(doc.current_content or "")
            # Split: signature fields go to stamps, everything else to fill_fields
            text_values: dict = {}
            sig_ids: dict[str, str] = {}
            for name, raw in all_values.items():
                if name in sig_field_names and isinstance(raw, str) and raw.startswith("signature:"):
                    sig_ids[name] = raw[len("signature:"):].strip()
                elif name not in sig_field_names:
                    text_values[name] = raw

            stamps: dict = {}
            if sig_ids:
                # SECURITY: filter by owner — same reason as render_pdf.
                _sig_q2 = db.query(Signature).filter(Signature.id.in_(list(sig_ids.values())))
                if user:
                    _sig_q2 = _sig_q2.filter(Signature.owner == user)
                rows = _sig_q2.all()
                by_id = {s.id: s for s in rows}
                for field_name, sid in sig_ids.items():
                    s = by_id.get(sid)
                    if not s:
                        continue
                    try:
                        stamps[field_name] = base64.b64decode(s.data_png)
                    except Exception as e:
                        logger.warning(f"Bad signature data for {sid}: {e}")

            filled_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
            _to_unlink.append(filled_path)
            try:
                fill_fields(pdf_path, filled_path, text_values)
            except Exception as e:
                logger.error(f"fill_fields failed for doc {doc_id}: {e}")
                _cleanup_temps()
                raise HTTPException(500, f"PDF fill failed: {e}")

            out_path = filled_path
            if stamps:
                stamped_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
                _to_unlink.append(stamped_path)
                try:
                    stamp_signatures(filled_path, stamped_path, stamps)
                    out_path = stamped_path
                except Exception as e:
                    logger.error(f"stamp_signatures failed for doc {doc_id}: {e}")

            # Burn freeform annotations (Text/Check/Sign drops) on top.
            annotations = parse_markdown_annotations(doc.current_content or "")
            if annotations:
                # Resolve any signature annotations to their PNG bytes.
                ann_sig_ids = [
                    a["value"][len("signature:"):].strip()
                    for a in annotations
                    if a.get("kind") == "signature"
                    and isinstance(a.get("value"), str)
                    and a["value"].startswith("signature:")
                ]
                ann_signature_pngs: dict[str, bytes] = {}
                if ann_sig_ids:
                    # SECURITY: filter by owner so a caller can't reference
                    # someone else's signature ID from doc markdown and have
                    # it stamped/exported.
                    _sig_q = db.query(Signature).filter(Signature.id.in_(ann_sig_ids))
                    if user:
                        _sig_q = _sig_q.filter(Signature.owner == user)
                    sig_rows = _sig_q.all()
                    for s in sig_rows:
                        try:
                            ann_signature_pngs[s.id] = base64.b64decode(s.data_png)
                        except Exception as e:
                            logger.warning(f"Bad annotation signature data for {s.id}: {e}")
                annotated_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
                _to_unlink.append(annotated_path)
                try:
                    stamp_annotations(out_path, annotated_path, annotations, ann_signature_pngs)
                    out_path = annotated_path
                except Exception as e:
                    logger.error(f"stamp_annotations failed for doc {doc_id}: {e}")

            # `B1007`: named by its title, and sent with the one header builder
            # every download uses (always `attachment`, the name whole in
            # `filename*`), not Starlette's.
            download_name = _pdf_export_name(doc.title, "annotated")
            return FileResponse(
                out_path,
                media_type="application/pdf",
                headers={"Content-Disposition": attachment_disposition(download_name)},
                background=BackgroundTask(_cleanup_temps),
            )
        finally:
            db.close()

    # ---- POST /api/document/{doc_id}/prepare-signed-reply ----
    @router.post("/api/document/{doc_id}/prepare-signed-reply")
    def prepare_signed_reply(doc_id: str, request: Request):
        """Bake the current PDF state (form fields + signature stamps +
        annotations) into a flattened PDF, drop it in COMPOSE_UPLOADS_DIR
        and return the reply context (To/Subject/threading headers) so the
        frontend can open a reply draft with this attachment pre-loaded.

        Requires the document to have source_email_* metadata (set when the
        doc was created via /api/email/attachment-as-doc). Otherwise 400.
        """
        import base64
        import tempfile
        import shutil
        import email as _email_mod
        from src.pdf_form_doc import (
            find_source_upload_id, parse_markdown_to_values,
            load_field_sidecar, parse_markdown_annotations,
        )
        from src.pdf_forms import fill_fields, stamp_signatures, stamp_annotations
        from core.database import Signature
        # `B1007`. The reply's attachment is staged the way every compose
        # attachment is (`B1000`): `COMPOSE_UPLOADS_DIR`, a `<hex>_<stored
        # name>` token, and the person's name kept beside it when it is not
        # storable as given. Imported here, at call time, as `_q` is below —
        # every routes module is loaded by then, so there is no cycle — rather
        # than re-deriving the directory and the token format a second time.
        from routes.email_helpers import (
            COMPOSE_UPLOADS_DIR, _new_compose_token, _remember_compose_name,
        )

        user = get_current_user(request)
        db = SessionLocal()
        try:
            doc = db.query(Document).filter(Document.id == doc_id).first()
            if not doc:
                raise HTTPException(404, "Document not found")
            _verify_doc_owner(db, doc, user)

            if not (doc.source_email_uid and doc.source_email_folder):
                raise HTTPException(400, "Document has no source email — cannot reply")

            # 1) Build the flattened PDF (same pipeline as export_pdf)
            upload_id = find_source_upload_id(doc.current_content or "")
            if not upload_id:
                raise HTTPException(400, "Document is not linked to a source PDF")
            pdf_path = _locate_current_user_upload(request, upload_id, user)
            if not pdf_path:
                raise HTTPException(404, f"Source PDF {upload_id} not found")

            schema = load_field_sidecar(pdf_path) or []
            sig_field_names = {f["name"] for f in schema if f.get("type") == "signature"}
            all_values = parse_markdown_to_values(doc.current_content or "")
            text_values: dict = {}
            sig_ids: dict[str, str] = {}
            for name, raw in all_values.items():
                if name in sig_field_names and isinstance(raw, str) and raw.startswith("signature:"):
                    sig_ids[name] = raw[len("signature:"):].strip()
                elif name not in sig_field_names:
                    text_values[name] = raw

            stamps: dict = {}
            if sig_ids:
                # SECURITY: filter by owner — same reason as render_pdf.
                _sig_q2 = db.query(Signature).filter(Signature.id.in_(list(sig_ids.values())))
                if user:
                    _sig_q2 = _sig_q2.filter(Signature.owner == user)
                rows = _sig_q2.all()
                by_id = {s.id: s for s in rows}
                for fname, sid in sig_ids.items():
                    s = by_id.get(sid)
                    if not s:
                        continue
                    try:
                        stamps[fname] = base64.b64decode(s.data_png)
                    except Exception:
                        pass

            import os
            _to_unlink: list[str] = []
            filled_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
            _to_unlink.append(filled_path)
            fill_fields(pdf_path, filled_path, text_values)
            out_path = filled_path
            if stamps:
                stamped_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
                _to_unlink.append(stamped_path)
                try:
                    stamp_signatures(filled_path, stamped_path, stamps)
                    out_path = stamped_path
                except Exception as e:
                    logger.warning(f"stamp_signatures failed for {doc_id}: {e}")

            annotations = parse_markdown_annotations(doc.current_content or "")
            if annotations:
                ann_sig_ids = [
                    a["value"][len("signature:"):].strip()
                    for a in annotations
                    if a.get("kind") == "signature"
                    and isinstance(a.get("value"), str)
                    and a["value"].startswith("signature:")
                ]
                ann_signature_pngs: dict[str, bytes] = {}
                if ann_sig_ids:
                    # SECURITY: filter by owner so a caller can't reference
                    # someone else's signature ID from doc markdown and have
                    # it stamped/exported.
                    _sig_q = db.query(Signature).filter(Signature.id.in_(ann_sig_ids))
                    if user:
                        _sig_q = _sig_q.filter(Signature.owner == user)
                    sig_rows = _sig_q.all()
                    for s in sig_rows:
                        try:
                            ann_signature_pngs[s.id] = base64.b64decode(s.data_png)
                        except Exception:
                            pass
                annotated_path = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False).name
                _to_unlink.append(annotated_path)
                try:
                    stamp_annotations(out_path, annotated_path, annotations, ann_signature_pngs)
                    out_path = annotated_path
                except Exception as e:
                    logger.warning(f"stamp_annotations failed for {doc_id}: {e}")

            # 2) Move/copy into COMPOSE_UPLOADS_DIR with the token format
            #    `<uuid>_<stored name>` that /api/email/send expects.
            token, filename = _new_compose_token(_pdf_export_name(doc.title, "signed"),
                                                 "signed.pdf")
            dest = COMPOSE_UPLOADS_DIR / token
            shutil.copyfile(out_path, str(dest))
            _remember_compose_name(token, filename, user)
            # Unlink the intermediate temp PDFs now that they've been
            # copied into COMPOSE_UPLOADS_DIR.
            for _p in _to_unlink:
                try:
                    os.unlink(_p)
                except FileNotFoundError:
                    pass
                except Exception as _e:
                    logger.warning(f"Could not unlink temp PDF {_p}: {_e}")

            # 3) Fetch the source email's headers so we can build a clean reply
            #    context (To/Subject/In-Reply-To/References).
            try:
                from routes.email_routes import _imap, _decode_header, _imap_uid_fetch
                from routes.email_helpers import _q
            except Exception:
                _imap = None
                _imap_uid_fetch = None
                _decode_header = lambda x: x or ""
                _q = lambda x: x or ""

            to_addr = ""
            from_name = ""
            subject = ""
            in_reply_to = doc.source_email_message_id or ""
            references = in_reply_to
            if _imap:
                try:
                    # `B1965`: the stored id is the message's IMAP UID, so it is
                    # fetched by UID (a plain FETCH reads it as a sequence
                    # number, another message once an older one was expunged),
                    # from the signed-in person's mailbox. Upstream Odysseus #7069.
                    with _imap(doc.source_email_account_id or None, owner=user or "") as conn:
                        conn.select(_q(doc.source_email_folder), readonly=True)
                        status, data = _imap_uid_fetch(conn, doc.source_email_uid, "(RFC822.HEADER)")
                    part = next((d for d in (data or []) if isinstance(d, tuple) and len(d) > 1), None)
                    m = _email_mod.message_from_bytes(part[1]) if status == "OK" and part else None
                    if m is not None and doc.source_email_message_id and (
                            (m.get("Message-ID") or "").strip() != doc.source_email_message_id.strip()):
                        # The UID names another message now (the folder's
                        # UIDVALIDITY changed): not the mail this answers.
                        m = None
                    if m is not None:
                        sender = _decode_header(m.get("From", ""))
                        from_name, to_addr = _email_mod.utils.parseaddr(sender)
                        if not to_addr:
                            to_addr = sender
                        subject = _decode_header(m.get("Subject", "") or "")
                        if subject and not subject.lower().startswith("re:"):
                            subject = "Re: " + subject
                        msg_refs = (m.get("References") or "").strip()
                        msg_in_reply = (m.get("Message-ID") or "").strip() or in_reply_to
                        in_reply_to = msg_in_reply
                        references = (msg_refs + " " + msg_in_reply).strip() if msg_refs else msg_in_reply
                except Exception as e:
                    logger.warning(f"prepare-signed-reply header fetch failed: {e}")

            return {
                "ok": True,
                "attachment": {
                    "token": token,
                    "filename": filename,
                    "size": dest.stat().st_size,
                },
                "reply": {
                    "to": to_addr,
                    "to_name": from_name,
                    "subject": subject,
                    "in_reply_to": in_reply_to,
                    "references": references,
                    "account_id": doc.source_email_account_id or None,
                    "source_uid": doc.source_email_uid,
                    "source_folder": doc.source_email_folder,
                    "source_message_id": doc.source_email_message_id,
                },
            }
        finally:
            db.close()

    # `P21-01`. Folders, on this router so they share its feature gate.
    from routes.document.document_folder_routes import register_document_folder_routes
    register_document_folder_routes(router)
    # `B2485`. Templates, on the same router and gate.
    from routes.document.document_template_routes import register_document_template_routes
    register_document_template_routes(router, upload_handler)
    # `B2488`: comments pinned to words in a document.
    from routes.document.document_comment_routes import register_document_comment_routes
    register_document_comment_routes(router)

    return router
