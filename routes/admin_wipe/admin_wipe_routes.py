# SPDX-License-Identifier: AGPL-3.0-or-later
"""Admin Danger Zone — per-category wipes.

Each endpoint is admin-only and truncates exactly one domain so the
user can selectively reset memory / skills / notes / etc. without
nuking everything. `chats` is the one way to delete every chat
(`wipe_every_session`, with their images); `/api/sessions/all` was retired.

URL shape: DELETE /api/admin/wipe/{kind}
Kinds: chats, memory, skills, notes, tasks, documents, gallery, calendar.
"""

import logging
import os
import shutil
from fastapi import APIRouter, HTTPException, Request

from core.middleware import require_admin
from core.database import (
    SessionLocal,
    Memory,
    Note,
    NoteVersion,
    Grant,
    ScheduledTask,
    TaskRun,
    Document,
    DocumentFolder,
    DocumentVersion,
    DocumentComment,
    GalleryImage,
    GalleryAlbum,
    CalendarEvent,
    CalendarCal,
)
from core.atomic_io import atomic_write_text
from core.shared_store import holding
from src.constants import DATA_DIR, SKILLS_DIR, SKILLS_FILE, GALLERY_DIR, GALLERY_UPLOADS_DIR

logger = logging.getLogger(__name__)


def _wipe_memory_files():
    """Blank memory.json + drop the per-owner tidy-state sidecar so the
    next audit doesn't try to diff against gone memories."""
    for name in ("memory.json", "memory_tidy_state.json"):
        p = os.path.join(DATA_DIR, name)
        if not os.path.exists(p):
            continue
        try:
            if name == "memory.json":
                with holding(p):
                    atomic_write_text(p, "[]")
            else:
                os.remove(p)
        except OSError as e:
            logger.warning(f"Could not reset {name}: {e}")


def _rmtree_quiet(path: str):
    """rmtree that doesn't crash if the path doesn't exist."""
    if os.path.isdir(path):
        try:
            shutil.rmtree(path)
        except OSError as e:
            logger.warning(f"Could not remove {path}: {e}")


def setup_admin_wipe_routes(session_manager):
    """The session_manager is passed in so we can also clear its
    in-memory cache when wiping chats — without it the DB is empty
    but the next /api/sessions returns stale entries."""
    router = APIRouter(prefix="/api/admin")

    @router.delete("/wipe/{kind}")
    def wipe(kind: str, request: Request):
        require_admin(request)
        kind = (kind or "").strip().lower()

        db = SessionLocal()
        try:
            if kind == "chats":
                # `B1453`: the thorough delete — the chats' images too — that
                # `DELETE /api/sessions/all` did and this door did not.
                from src.session_image_cleanup import wipe_every_session
                done = wipe_every_session(db, session_manager)
                return {"status": "deleted", "kind": kind, "count": done["count"],
                        "images_deleted": done["images_deleted"]}

            if kind == "memory":
                count = db.query(Memory).count()
                db.query(Memory).delete()
                db.commit()
                _wipe_memory_files()
                # Drop the vector store too so semantic search doesn't
                # return ghosts. Lazy import — chromadb may not be
                # initialised in every deployment.
                try:
                    from src.memory_vector import get_memory_vector_store
                    mv = get_memory_vector_store()
                    if mv and hasattr(mv, "clear"):
                        mv.clear()
                except Exception as e:
                    logger.info(f"Memory vector clear skipped: {e}")
                return {"status": "deleted", "kind": kind, "count": count}

            if kind == "skills":
                # Skills live as SKILL.md files under data/skills/. Drop
                # the entire directory; the SkillsManager re-creates the
                # tree on next write.
                skills_dir = SKILLS_DIR
                count = 0
                if os.path.isdir(skills_dir):
                    # Count SKILL.md files for the response — quick walk.
                    for _, _, files in os.walk(skills_dir):
                        count += sum(1 for f in files if f == "SKILL.md")
                    _rmtree_quiet(skills_dir)
                # Legacy fallback file
                legacy = SKILLS_FILE
                if os.path.exists(legacy):
                    try:
                        os.remove(legacy)
                    except OSError:
                        pass
                return {"status": "deleted", "kind": kind, "count": count}

            if kind == "notes":
                count = db.query(Note).count()
                db.query(NoteVersion).delete()  # `B2491`: their past versions too
                from src import access as grants  # `B2554`: and their shares
                for row in grants.live(db.query(Grant), Grant).filter(Grant.kind == "note").all():
                    grants.take_back(db, row, by=None, as_admin=True)
                db.query(Note).delete()
                db.commit()
                return {"status": "deleted", "kind": kind, "count": count}

            if kind == "tasks":
                # `P22-05`. A workflow is a document started by a task, so a
                # wipe of the tasks is a wipe of the workflows too: left behind,
                # each document would point at nothing (its `task_id` set to
                # NULL by the foreign key) and still be listed. Children first —
                # node records, then runs, then versions and documents, then
                # the tasks — so nothing depends on the database's cascade
                # being switched on.
                from core.database import TaskRunNode, TaskRunNodeOutput, Workflow, WorkflowVersion
                # `B1890`: a record's whole output, kept beside it, first.
                db.query(TaskRunNodeOutput).delete(synchronize_session=False)
                db.query(TaskRunNode).delete(synchronize_session=False)
                # TaskRun rows reference tasks via FK — clear them first.
                db.query(TaskRun).delete()
                workflows = db.query(Workflow).count()
                db.query(WorkflowVersion).delete(synchronize_session=False)
                db.query(Workflow).delete(synchronize_session=False)
                count = db.query(ScheduledTask).count()
                db.query(ScheduledTask).delete()
                db.commit()
                return {"status": "deleted", "kind": kind, "count": count,
                        "workflows": workflows}

            if kind == "documents":
                # DocumentVersion FKs Document — clear children first.
                db.query(DocumentVersion).delete()
                db.query(DocumentComment).delete()   # `B2488`
                count = db.query(Document).count()
                db.query(Document).delete()
                # `P21-01`. The folders go with the documents: a wipe that left
                # every folder standing empty would not be a wiped library.
                db.query(DocumentFolder).delete()
                db.commit()
                return {"status": "deleted", "kind": kind, "count": count}

            if kind == "gallery":
                count = db.query(GalleryImage).count() + db.query(GalleryAlbum).count()
                db.query(GalleryImage).delete()
                db.query(GalleryAlbum).delete()
                db.commit()
                # Also drop the upload dir so disk doesn't keep orphans.
                _rmtree_quiet(GALLERY_DIR)
                _rmtree_quiet(GALLERY_UPLOADS_DIR)
                return {"status": "deleted", "kind": kind, "count": count}

            if kind == "calendar":
                # Events FK calendars — clear children first, then both.
                db.query(CalendarEvent).delete()
                count = db.query(CalendarCal).count()
                db.query(CalendarCal).delete()
                db.commit()
                return {"status": "deleted", "kind": kind, "count": count}

            raise HTTPException(400, f"Unknown wipe kind: {kind!r}")
        except HTTPException:
            raise
        except Exception as e:
            db.rollback()
            logger.exception(f"Wipe {kind} failed")
            raise HTTPException(500, f"Wipe {kind} failed: {e}")
        finally:
            db.close()

    return router
