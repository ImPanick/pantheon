# SPDX-License-Identifier: AGPL-3.0-or-later
# routes/personal_routes.py
"""Routes for personal documents management."""
import asyncio
import hashlib
import os
import logging
import shutil
from typing import Any, Dict, Iterable, List, NamedTuple, Tuple
from fastapi import APIRouter, HTTPException, Query, Request, UploadFile, File, Depends
from fastapi.concurrency import run_in_threadpool
from src.request_models import DirectoryRequest
from core.constants import BASE_DIR, PERSONAL_DIR, PERSONAL_UPLOADS_DIR
from src.rag_singleton import get_rag_manager, rag_unavailable_reason
from src.auth_helpers import require_privilege, require_user
from core.middleware import require_operator
from src.upload_handler import secure_filename
from src.file_names import create_unique, display_name, split_extension, stored_name
from src.upload_limits import resolve_byte_limit

UPLOADS_DIR = PERSONAL_UPLOADS_DIR

logger = logging.getLogger(__name__)

# A sample, not the whole list: a directory of 50,000 unreadable files must not
# turn one add_directory response into a 50,000-entry payload (`B75`). The
# counts in `skipped_count` / `skipped_reasons` stay whole either way.
_SKIP_REPORT_LIMIT = 50


def _skips_under(entries, directory: str) -> List[Dict[str, str]]:
    """The skip records from `entries` that sit under `directory` (`B75`).

    The docs manager re-walks every tracked directory on refresh, so its report
    covers more than the directory just added. Matching is on a path boundary,
    not a string prefix — adding `/docs` must not pull in `/docs2` — the same
    rule `PersonalDocsManager.add_directory` and `VectorRAG.remove_directory`
    already use.
    """
    root = os.path.abspath(directory)
    out: List[Dict[str, str]] = []
    for entry in entries or []:
        if not isinstance(entry, dict):
            continue
        path = os.path.abspath(str(entry.get("path") or ""))
        if path == root or path.startswith(root + os.sep):
            out.append({"path": entry.get("path"), "reason": entry.get("reason")})
    return out


def _merge_skips(*reports) -> List[Dict[str, str]]:
    """Union of several skip reports, deduped by path, order preserved.

    Two indexes, one answer. With the shared extractor register the two reports
    are identical by construction; merging rather than picking one means that if
    they ever diverge again the user is told about the file, not about whichever
    indexer happened to be read.
    """
    seen = set()
    out: List[Dict[str, str]] = []
    for report in reports:
        for entry in report or []:
            if not isinstance(entry, dict):
                continue
            path = entry.get("path")
            if path in seen:
                continue
            seen.add(path)
            out.append({"path": path, "reason": entry.get("reason")})
    return out

def _safe_folder_name(owner: str | None) -> str:
    """The folder-safe form of a name. Not one person's: `ann lee` and
    `ann_lee` have the same one, and so does every name with no ASCII in it."""
    return secure_filename((owner or "local").strip())[:80] or "local"


def _personal_upload_dir_for_owner(owner: str | None, *, create: bool = True) -> str:
    """Return the per-owner upload directory used for direct RAG uploads.

    One person's and nobody else's: a name that is its own safe form is the
    folder's name, and any other gets its safe form and a hash of the name,
    joined by a character no safe form can hold."""
    name = (owner or "local").strip() or "local"
    owner_segment = _safe_folder_name(name)
    if owner_segment != name:
        owner_segment += "~" + hashlib.sha256(name.encode("utf-8")).hexdigest()[:10]
    upload_dir = os.path.abspath(os.path.join(UPLOADS_DIR, owner_segment))
    base_abs = os.path.abspath(UPLOADS_DIR)
    if os.path.commonpath([upload_dir, base_abs]) != base_abs:
        raise ValueError("Unsafe upload owner path")
    if create:
        os.makedirs(upload_dir, exist_ok=True)
    return upload_dir


def _unique_personal_upload_path(upload_dir: str, original_name: str | None) -> Tuple[str, str, str]:
    """Reserve the path a personal upload is stored at, and say what it is called.

    Returns ``(path, stored_name, display_name)``.

    `P21-03`. This used to store every file as
    ``<secure_filename stem>-<ten random hex><ext>`` — so `Q3 Board Pack –
    final (v2).pdf` sat in the person's folder as
    `Q3_Board_Pack_final_v2-85e79bb862.pdf`, renamed even when nothing was
    there to collide with, and the name the index and the RAG sources showed
    was the ASCII fold. The file is now stored under its own name made
    storable (`file_names.stored_name`), with `` (2)`` only when the name is
    taken; the display name is the person's own.

    The path is *created* here (empty, ``O_EXCL``) rather than only chosen, so
    two uploads of one name — in one request, or racing — can never be handed
    the same path: the second sees the first and takes `` (2)``. The caller
    removes the empty file if it then refuses the upload.
    """
    shown = display_name(original_name, "upload")
    file_path = create_unique(upload_dir, stored_name(shown))
    upload_abs = os.path.abspath(upload_dir)
    if os.path.commonpath([os.path.abspath(file_path), upload_abs]) != upload_abs:
        try:
            os.remove(file_path)
        except OSError:
            pass  # an empty placeholder left behind is harmless; the refusal below is what matters
        raise ValueError("Unsafe upload filename")
    return os.path.abspath(file_path), os.path.basename(file_path), shown


def _unique_existing_target(path: str) -> str:
    """Return a non-existing sibling path for rename collision handling.

    `P21-03`: `` (2)``, `` (3)``… — the suffix every other readable store uses
    — where it was ten random hex characters.
    """
    if not os.path.exists(path):
        return path
    directory, name = os.path.split(path)
    stem, ext = split_extension(name)
    n = 2
    while True:
        candidate = os.path.join(directory, f"{stem} ({n}){ext}")
        if not os.path.exists(candidate):
            return candidate
        n += 1


def _remove_empty_tree(path: str) -> None:
    """Best-effort removal of empty directories under ``path``."""
    if not os.path.isdir(path):
        return
    for root, dirs, _files in os.walk(path, topdown=False):
        for dirname in dirs:
            candidate = os.path.join(root, dirname)
            try:
                os.rmdir(candidate)
            except OSError:
                pass
    try:
        os.rmdir(path)
    except OSError:
        pass


def _account_names() -> List[str]:
    try:
        from src.auth_manager_access import shared_auth_manager
        return [str(u.get("username") or "") for u in shared_auth_manager().list_users()]
    except Exception as e:  # noqa: BLE001 — no accounts to read: single-user, or before setup
        logger.debug("no account list to compare upload folders with: %s", e)
        return []


def upload_folder_sharers(directory: str, *, but: Iterable[str] = ()) -> List[str]:
    """The accounts, other than *but*, whose uploads may be in *directory*
    because its name is the safe form of theirs. The account it is the own
    folder of comes first."""
    directory = os.path.abspath(directory)
    if os.path.dirname(directory) != os.path.abspath(UPLOADS_DIR):
        return []
    folder = os.path.basename(directory)
    but = set(but)
    return sorted((n for n in _account_names() if n and n not in but and _safe_folder_name(n) == folder),
                  key=lambda n: (n != folder, n))


class _UploadFolder(NamedTuple):
    path: str
    files: List[str]     # this person's
    untold: List[str]    # may be theirs or another account's: nothing says which
    whole: bool          # nobody else's file is, or could be, in it
    sharers: List[str]   # the other accounts that have, or may have, files in it


def personal_upload_folders(owner: str, *, personal_docs_manager: Any = None, rag_manager: Any = None,
                            also: Iterable[str] = ()) -> List[_UploadFolder]:
    """Where *owner*'s uploads are, and which files there are theirs: their own
    folder, and the one named by the safe form of their name, which is where
    uploads were kept before each person had their own. In a folder another
    account's name leads to as well, a file is theirs when the record of
    uploads or its chunks in the index say so. *also* is a name this same
    person has too (a rename under way)."""
    me = {owner, *also}
    own = _personal_upload_dir_for_owner(owner, create=False)
    before = os.path.join(os.path.abspath(UPLOADS_DIR), _safe_folder_name(owner))
    others = set(_account_names()) - me
    out = []
    for folder in dict.fromkeys((own, before)):
        sharers = upload_folder_sharers(folder, but=me)
        told: Dict[str, str] = {}
        if sharers and callable(getattr(rag_manager, "owners_under", None)):
            told.update(rag_manager.owners_under(folder))
        if callable(getattr(personal_docs_manager, "owners_under", None)):
            told.update(personal_docs_manager.owners_under(folder))
        files, untold, theirs = [], [], set()
        for root, _dirs, names in os.walk(folder):
            for name in names:
                path = os.path.join(root, name)
                whose = told.get(path)
                if whose in me:
                    files.append(path)
                elif whose in others:
                    theirs.add(whose)
                elif not sharers:
                    files.append(path)      # unrecorded, or of an account that is gone
                elif not whose:
                    untold.append(path)
        sharers += sorted(theirs - set(sharers))
        out.append(_UploadFolder(folder, files, untold, not sharers, sharers))
    return out


def erase_personal_uploads(owner: str, *, personal_docs_manager: Any = None, rag_manager: Any = None) -> int:
    """Remove *owner*'s uploads, their chunks and their folder. A folder other
    accounts have files in keeps everything that is not known to be
    *owner*'s. Answers how many files went."""
    pdm, rag, removed = personal_docs_manager, rag_manager, 0
    for folder in personal_upload_folders(owner, personal_docs_manager=pdm, rag_manager=rag):
        if not os.path.isdir(folder.path):
            continue
        if folder.whole:
            if callable(getattr(rag, "remove_directory", None)):
                rag.remove_directory(folder.path)
            if folder.path in getattr(pdm, "indexed_directories", []):
                pdm.remove_directory(folder.path)
            shutil.rmtree(folder.path)
            removed += len(folder.files)
            continue
        for path in folder.files:
            if callable(getattr(rag, "delete_by_source", None)):
                rag.delete_by_source(path)
            os.remove(path)
            removed += 1
        _leave_shared_folder(folder, (owner,), pdm)
    if removed and callable(getattr(pdm, "own_files", None)):
        pdm.own_files({})       # drops the records of the files that are gone
        pdm.name_files({})
        if pdm.index_built:
            pdm.refresh_index()
    return removed


def _leave_shared_folder(folder: _UploadFolder, names: Iterable[str], pdm: Any) -> None:
    """After one person's files left a folder others have files in: it goes
    when it is empty, and is another sharer's when it was listed as theirs."""
    _remove_empty_tree(folder.path)
    if not os.path.isdir(folder.path):
        if folder.path in getattr(pdm, "indexed_directories", []):
            pdm.remove_directory(folder.path)
    elif getattr(pdm, "directory_owners", {}).get(folder.path) in set(names):
        pdm.give_directory(folder.path, folder.sharers[0])


def rename_personal_upload_owner(
    old_owner: str,
    new_owner: str,
    *,
    personal_docs_manager: Any = None,
    rag_manager: Any = None,
) -> Dict[str, Any]:
    """Move direct personal uploads and rewrite RAG owner metadata on user rename.
    In a folder another account has files in, only this person's are moved."""
    pdm = personal_docs_manager
    folders = personal_upload_folders(old_owner, personal_docs_manager=pdm, rag_manager=rag_manager,
                                      also=(new_owner,))
    old_dir = folders[0].path
    new_dir = _personal_upload_dir_for_owner(new_owner, create=False)
    path_map: Dict[str, str] = {}
    moved_files = 0

    for folder in folders:
        if folder.untold:
            logger.warning("%d file(s) in %s stay there: two accounts' uploads share the folder and nothing "
                           "says whose they are", len(folder.untold), folder.path)
        if folder.path == new_dir:
            continue
        for source in folder.files:
            target = os.path.join(new_dir, os.path.relpath(source, folder.path))
            os.makedirs(os.path.dirname(target), exist_ok=True)
            target = _unique_existing_target(target)
            shutil.move(source, target)
            path_map[source] = target
            moved_files += 1
        if folder.whole:
            _remove_empty_tree(folder.path)

    if pdm is not None:
        rename_directory = getattr(pdm, "rename_directory", None)
        for folder in folders:
            if folder.whole and callable(rename_directory):
                rename_directory(folder.path, new_dir, path_map=path_map)
            elif folder.path in getattr(pdm, "indexed_directories", []):
                # The folder stays listed for the others; this person's own
                # is listed beside it, and what is recorded by path follows.
                if any(source in path_map for source in folder.files):
                    pdm.add_directory(new_dir, index=False, owner=new_owner)
                    pdm.rename_directory(new_dir, new_dir, path_map=path_map)
                if folder.path != new_dir:
                    _leave_shared_folder(folder, (old_owner,), pdm)
        # `B1639`: the folders recorded as theirs, refilled under the new name.
        rename_folders_owner = getattr(pdm, "rename_owner", None)
        if callable(rename_folders_owner):
            rename_folders_owner(old_owner, new_owner)
        if path_map and callable(getattr(pdm, "own_files", None)):
            pdm.own_files(dict.fromkeys(path_map.values(), new_owner))

    rag_result = None
    if rag_manager is not None:
        rename_owner = getattr(rag_manager, "rename_owner", None)
        if callable(rename_owner):
            rag_result = rename_owner(
                old_owner,
                new_owner,
                path_map=path_map,
                path_prefixes=[(f.path, new_dir) for f in folders if f.path != new_dir],
            )

    return {
        "old_dir": old_dir,
        "new_dir": new_dir,
        "moved_files": moved_files,
        "path_map": path_map,
        "rag_result": rag_result,
    }


def setup_personal_routes(personal_docs_manager, rag_manager, rag_available):
    """
    Setup personal documents related routes.

    Args:
        personal_docs_manager: PersonalDocsManager instance
        rag_manager: RAG manager instance (may be None)
        rag_available: Boolean indicating if RAG is available

    Returns:
        APIRouter instance with personal docs routes
    """
    router = APIRouter(prefix="/api/personal")

    # Serializes directory index jobs across requests. Indexing runs in the
    # threadpool (#5558), so concurrent requests would otherwise run in parallel
    # and race PersonalDocsManager's unsynchronized list mutations and file
    # writes; before the threadpool move they serialized on the blocked event
    # loop, so one-at-a-time is behavior parity.
    #
    # An asyncio.Lock acquired in the async handler BEFORE offloading: a waiting
    # request parks on the event loop instead of pinning a threadpool worker (an
    # earlier threading.Lock taken INSIDE the worker meant queued jobs held pool
    # tokens while blocked, starving every other run_in_threadpool caller).
    # add/remove/reload all take this lock, so their mutations never interleave.
    # Per-router (not module-global) so each app binds it to its own event loop.
    # Scope is the single process: multi-worker deployments would need a shared
    # lock (out of scope for #5558).
    _index_job_lock = asyncio.Lock()

    def _rag():
        """Get the current RAG manager, retrying init if needed."""
        return get_rag_manager()

    def _resolve_allowed_personal_dir(directory: str) -> str:
        """Resolve a user-supplied personal-docs path under the allowed root."""
        if not directory:
            raise HTTPException(400, "Directory path is required")

        # realpath (not abspath) so a symlink inside PERSONAL_DIR that points
        # outside it is resolved before the commonpath confinement check below;
        # abspath only normalises `..` and would let such a symlink escape.
        base_abs = os.path.realpath(PERSONAL_DIR)
        candidate = directory if os.path.isabs(directory) else os.path.join(base_abs, directory)
        resolved = os.path.realpath(candidate)
        try:
            in_base = os.path.commonpath([resolved, base_abs]) == base_abs
        except ValueError:
            in_base = False
        if not in_base:
            raise HTTPException(403, "Directory must be inside personal documents")
        return resolved
    
    @router.get("")
    def api_personal_list(owner: str = Depends(require_user), _operator: None = Depends(require_operator)):
        """Enhanced version that includes directories.

        `B1568`. On the operator's gate, as the four writes below it are. It
        was `require_admin` while reload, add, remove directory and delete file
        asked `require_operator`, so the Knowledge index card an operator could
        act through was hidden from them, and a file could be dropped from the
        index only by somebody who already knew its path. What it lists — each
        indexed file's name, size and path, and the directories the indexer is
        pointed at — is the corpus those writes already reach: an operator who
        can point the indexer at a host directory and drop any file from it
        learns nothing here they could not make true. The index has no owner
        column (`.pantheon/P11-AUTH-MAP.md`), which is a data-model question
        the operator tier does not change.
        """
        files = [{"name": f["name"], "size": f["size"], "path": f.get("path", "")} for f in personal_docs_manager.index]
        directories = personal_docs_manager.get_indexed_directories() if hasattr(personal_docs_manager, "get_indexed_directories") else []
        # `BRAIN-M-5` (P23-02): whether the index behind the list is up, and
        # the sentence saying why not — both RAG panels draw it.
        reason = rag_unavailable_reason()
        return {"files": files, "directories": directories,
                "healthy": not reason, "reason": reason}
    
    @router.post("/reload")
    async def api_personal_reload(owner: str = Depends(require_user), _operator: None = Depends(require_operator)):
        # refresh_index() re-extracts text across every tracked directory —
        # blocking work. Take the shared job lock (so it cannot race an add /
        # remove) and run it off the event loop.
        async with _index_job_lock:
            await run_in_threadpool(personal_docs_manager.refresh_index)
        # `B1187`. The files are re-read either way; what the answer must not do
        # is call that a reloaded index when the index behind it is off. It said
        # `ok: true` and Settings drew "Index reloaded: 0 documents" over a dead
        # one. `ok` is false with the sentence saying why, as the list says it.
        reason = rag_unavailable_reason()
        return {"ok": not reason, "count": len(personal_docs_manager.index),
                "reason": reason}
    
    @router.post("/add_directory")
    async def add_directory_to_rag(
        request: Request,
        directory_request: DirectoryRequest,
        owner: str = Depends(require_user), _operator: None = Depends(require_operator),
    ):
        """
        Add a directory and all its subdirectories/files to the RAG index.
        
        Args:
            directory_request: Directory request model containing the directory path
            
        Returns:
            JSON response with indexing results
        """
        directory = directory_request.directory
        try:
            directory = _resolve_allowed_personal_dir(directory)
            
            # Security check - ensure directory exists and is accessible
            if not os.path.exists(directory):
                raise HTTPException(404, f"Directory not found: {directory}")
            
            if not os.path.isdir(directory):
                raise HTTPException(400, f"Path is not a directory: {directory}")
            
            logger.info(f"Adding directory to RAG: {directory}")
            
            # Use the RAGManager to index the directory
            rag = _rag()
            if rag:
                def _index_directory():
                    result = rag.index_personal_documents(directory, owner=owner)
                    if result["success"]:
                        # Also update the personal_docs_manager to track this
                        # directory. Kept inside the offloaded call: it triggers
                        # refresh_index(), which re-extracts text across tracked
                        # directories.
                        # `B1639`: with its owner, so an index that comes
                        # back empty is refilled under the same one.
                        personal_docs_manager.add_directory(directory, index=False, owner=owner)
                        # `B75`. One click builds two indexes over this
                        # directory. They used to read two hand-maintained
                        # extension lists that agreed on four of sixteen, so a
                        # file could be in one index and not the other with
                        # nothing saying so. Both now derive from the extractor
                        # register and share one walk, so a file is either in
                        # both or reported here with a reason. The two reports
                        # are merged rather than one being trusted: if they ever
                        # diverge again, the union is what the user sees.
                        result["skipped"] = _merge_skips(
                            result.get("skipped"),
                            _skips_under(getattr(personal_docs_manager, "skipped", None), directory),
                        )
                        result["skipped_count"] = len(result["skipped"])
                    return result

                # Indexing walks, embeds, and stores the whole tree — minutes
                # on a real directory. The handler is async, so calling it
                # inline runs it on the event loop and every other request
                # queues behind it until it finishes (#5558). Serialize on the
                # async job lock BEFORE offloading so a queued request parks on
                # the loop instead of pinning a threadpool worker.
                async with _index_job_lock:
                    result = await run_in_threadpool(_index_directory)

                if result["success"]:
                    skipped = result.get("skipped") or []
                    reasons: dict[str, int] = {}
                    for entry in skipped:
                        reasons[entry["reason"]] = reasons.get(entry["reason"], 0) + 1
                    message = f"Successfully indexed {result['indexed_count']} chunks from {directory}"
                    if skipped:
                        # Say it in the message too. A count in a field nothing
                        # renders is the same silence this row is about.
                        message += "; skipped " + ", ".join(
                            f"{n} {reason}" for reason, n in sorted(reasons.items())
                        )
                    return {
                        "success": True,
                        "message": message,
                        "indexed_count": result["indexed_count"],
                        "failed_count": result.get("failed_count", 0),
                        # Capped: a directory of 50,000 unreadable files must not
                        # become a 50,000-entry JSON response. The counts are
                        # whole; the list is a sample.
                        "skipped": skipped[:_SKIP_REPORT_LIMIT],
                        "skipped_count": len(skipped),
                        "skipped_reasons": reasons,
                        "directory": directory
                    }
                else:
                    raise HTTPException(500, result.get("message", "Failed to index directory"))
            else:
                raise HTTPException(503, "RAG system is not available")
                
        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error adding directory to RAG: {e}")
            raise HTTPException(500, f"Failed to add directory: {str(e)}")
    
    @router.delete("/remove_directory")
    async def remove_directory_from_rag(directory: str = Query(...), owner: str = Depends(require_user), _operator: None = Depends(require_operator)):
        """
        Remove a directory from the RAG index.

        Args:
            directory: Path to the directory to remove

        Returns:
            JSON response confirming removal
        """
        try:
            # Confine to PERSONAL_DIR — parity with add_directory_to_rag (which
            # resolves the path the same way). Without this, an arbitrary or
            # `..`-escaping path is passed straight to
            # personal_docs_manager.remove_directory / rag.remove_directory.
            directory = _resolve_allowed_personal_dir(directory)

            logger.info(f"Removing directory from RAG: {directory}")

            rag = _rag()

            def _remove_directory():
                # Always remove from personal_docs_manager tracking. This
                # mutates the same unsynchronized list/index an add job touches
                # and re-extracts text (refresh_index), so it is blocking work.
                if hasattr(personal_docs_manager, 'remove_directory'):
                    personal_docs_manager.remove_directory(directory)
                # Remove from RAG vector store (best-effort).
                if rag:
                    try:
                        rag.remove_directory(directory)
                    except Exception as e:
                        logger.warning(f"RAG removal failed for directory {directory}: {e}")

            # Same job lock as add/reload so remove cannot interleave with an
            # in-flight add; offloaded off the event loop.
            async with _index_job_lock:
                await run_in_threadpool(_remove_directory)

            return {
                "success": True,
                "message": f"Successfully removed {directory} from RAG index",
                "directory": directory
            }

        except HTTPException:
            raise
        except Exception as e:
            logger.error(f"Error removing directory from RAG: {e}")
            raise HTTPException(500, f"Failed to remove directory: {str(e)}")
    
    @router.post("/upload")
    async def upload_files_to_rag(request: Request, files: List[UploadFile] = File(...)):
        """Upload files directly into RAG. Supports text and PDF."""
        user = require_privilege(request, "can_use_documents")
        rag = _rag()
        if not rag:
            # `BRAIN-M-4` (P23-02): the reason the server knows, not a guess.
            raise HTTPException(503, rag_unavailable_reason()
                                or "RAG is off: the document index did not start. The server log says why.")

        upload_dir = _personal_upload_dir_for_owner(user)

        total_indexed = 0
        total_failed = 0
        uploaded_files = []
        named: Dict[str, str] = {}   # `B1641`: stored path -> the name it was uploaded under
        stored: List[str] = []

        # Chunking, embedding and the tracking update are blocking work over the
        # same vector/tracking state add_directory mutates (#5634). Take the
        # shared job lock BEFORE offloading so a queued request parks on the loop
        # instead of pinning a threadpool worker, matching add_directory.
        # Read and process one capped payload at a time so a multi-file request
        # cannot retain len(files) * the cap in memory. `P12-03`: the cap is
        # resolved once for the whole request, not per file, so a save that
        # lands mid-batch cannot apply two different limits to one upload.
        _personal_cap = resolve_byte_limit("personal_upload_max_bytes", user)   # `B932`: the caller's
        async with _index_job_lock:
            for upload in files:
                try:
                    file_path, stored_name, safe_name = _unique_personal_upload_path(
                        upload_dir, upload.filename
                    )
                    content_bytes = await upload.read(_personal_cap + 1)
                    if len(content_bytes) > _personal_cap:
                        logger.warning(f"Rejected oversized personal upload: {upload.filename!r}")
                        total_failed += 1
                        # `P21-03`: the path was reserved as an empty file.
                        try:
                            os.remove(file_path)
                        except OSError:
                            pass  # already gone, or an empty file — the upload is refused either way
                        continue

                    def _index_upload():
                        with open(file_path, "wb") as f:
                            f.write(content_bytes)

                        ext = os.path.splitext(safe_name)[1].lower()
                        # `B162`/`B180`. This was the seam's fourth answer to
                        # "can we read this file": `.pdf` through pypdf and
                        # **everything else** through
                        # `content_bytes.decode("utf-8", errors="replace")`. It
                        # asked no register at all, so a `.docx` uploaded here
                        # was indexed as the replacement characters of its own
                        # deflated zip — measured on a 40-paragraph document,
                        # 3 chunks that are 30% U+FFFD and contain **no word of
                        # the document**, where the extractor finds 10 chunks of
                        # its prose — while the same file attached to a chat was
                        # extracted properly. A legacy-encoded `.txt` lost its
                        # accented characters the same way `read_text_file` lost
                        # them. `extract_index_text` is the one dispatch: the
                        # registers pick the extractor, and for a suffix no
                        # register names the bytes decide, which is why a
                        # `.toml` or a `.conf` uploaded here is still indexed.
                        from src.personal_docs import extract_index_text
                        text, _reason = extract_index_text(file_path, safe_name)

                        if not text or not text.strip():
                            return 0, 1, None

                        indexed = 0
                        failed = 0
                        chunks = rag._split_into_chunks(text, chunk_size=500)
                        for i, chunk in enumerate(chunks):
                            metadata = {
                                "source": file_path,
                                "filename": safe_name,
                                "stored_filename": stored_name,
                                "directory": upload_dir,
                                "type": ext,
                                "chunk_id": i,
                            }
                            if user:
                                metadata["owner"] = user
                            if rag.add_document(chunk, metadata):
                                indexed += 1
                            else:
                                failed += 1
                        return indexed, failed, safe_name

                    stored.append(file_path)
                    indexed, failed, uploaded_name = await run_in_threadpool(_index_upload)
                    total_indexed += indexed
                    total_failed += failed
                    if uploaded_name:
                        uploaded_files.append(uploaded_name)
                        named[file_path] = uploaded_name
                except Exception as e:
                    logger.error(f"Failed to upload/index {upload.filename}: {e}")
                    total_failed += 1

            # `B1641`. The name each file was uploaded under, which its chunks
            # carry as `filename`, kept beside the folder's owner: a refill
            # (`B1639`) reads the stored file, whose own name is the storable
            # form, and gives its chunks this one again. `B1644`: recorded
            # before the folder is tracked, because tracking a new folder
            # builds the listing, which names each upload from this record.
            own_files = getattr(personal_docs_manager, "own_files", None)
            if stored and user and callable(own_files):
                await run_in_threadpool(own_files, dict.fromkeys(stored, user))
            name_files = getattr(personal_docs_manager, "name_files", None)
            if named and callable(name_files):
                await run_in_threadpool(name_files, named)
            # Same transition, same lock: the tracking update must not land
            # while another job is mid-write over the same state.
            if uploaded_files and hasattr(personal_docs_manager, "add_directory"):
                tracked = os.path.abspath(upload_dir) in (
                    getattr(personal_docs_manager, "indexed_directories", None) or ())
                await run_in_threadpool(
                    personal_docs_manager.add_directory, upload_dir, index=False, owner=user
                )
                # `B1644`. A folder already tracked is not listed again by
                # `add_directory`, so an upload into it — the person's second
                # — was missing from the listing until a reload, and the panel
                # reloads the listing straight after an upload. Built now when
                # it has been built (an unbuilt one is built when first read).
                refresh = getattr(personal_docs_manager, "refresh_index", None)
                if tracked and callable(refresh) and getattr(personal_docs_manager, "index_built", False):
                    await run_in_threadpool(refresh)

        return {
            "success": True,
            "uploaded": uploaded_files,
            "indexed_count": total_indexed,
            "failed_count": total_failed,
        }

    @router.delete("/file")
    async def delete_file_from_rag(filepath: str = Query(...), owner: str = Depends(require_user), _operator: None = Depends(require_operator)):
        """Delete a specific file from RAG index and optionally from disk."""
        try:
            def _delete_file():
                # Remove chunks from RAG vector store (best-effort)
                removed = 0
                rag = _rag()
                # The caller's own uploads, read before the chunks that may
                # say whose a file is are gone. The folder is resolved and the
                # file is not, so a link out of it is never followed.
                target = os.path.realpath(filepath)
                theirs = any(
                    target == os.path.join(os.path.realpath(os.path.dirname(f)), os.path.basename(f))
                    for folder in personal_upload_folders(
                        owner, personal_docs_manager=personal_docs_manager, rag_manager=rag)
                    for f in folder.files)
                if rag:
                    try:
                        removed = rag.delete_by_source(filepath)
                    except Exception as e:
                        logger.warning(f"RAG removal failed for {filepath}: {e}")

                # Delete file from disk if it's the caller's own upload, not
                # merely under the shared uploads root, so one admin can't
                # delete another user's personal files by path.
                deleted_from_disk = False
                if theirs:
                    try:
                        os.remove(target)
                        deleted_from_disk = True
                    except FileNotFoundError:
                        pass  # already gone — race with another request or cleanup

                # Exclude the file from the listing (persists across restarts)
                personal_docs_manager.exclude_file(filepath)
                return removed, deleted_from_disk

            # Vector removal, the disk unlink and the exclusion write are one
            # transition over the same state add_directory mutates (#5634), and
            # all three block. Take the shared job lock BEFORE offloading, as
            # add_directory does.
            async with _index_job_lock:
                removed, deleted_from_disk = await run_in_threadpool(_delete_file)

            return {
                "success": True,
                "removed_chunks": removed,
                "deleted_from_disk": deleted_from_disk,
            }
        except Exception as e:
            logger.error(f"Failed to delete file {filepath}: {e}")
            raise HTTPException(500, f"Failed to delete file: {str(e)}")

    return router
