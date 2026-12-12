# SPDX-License-Identifier: AGPL-3.0-or-later
"""Review requests between people in a shared Code project (`B2566`).

Team collaboration plan, phase 8, part 3 (the owner, 2026-12-11: *"Shared
chats, shared IDE access (on select repos/projects) etc…"*; the plan: "review
requests between people"). Someone who edits a shared project
(`src/code_projects.py`) asks someone else who can open it to look at the
files they changed, with a note. The reviewer finds the request in their
inbox and in the Code window, opens the files, and answers: approved, or
changes asked for, in words. The person who asked hears the answer, and can
withdraw a request nobody has answered.

What holds:

* only an owner or an editor asks, and only someone the project is shared
  with (asked on every call, so a share taken back stops it) is asked;
* nobody asks themself, and the paths are the project's own, never `..`;
* only the reviewer answers, once; only the asker withdraws, while open;
* each person sees the requests they made or were asked, nobody else's;
* people are account ids: a rename moves nothing, and an erased person is
  "Former member" on a request whose words stay (`forget_account`).
"""
from __future__ import annotations

import json
import posixpath
import uuid
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from src import access as grants
from src.design_access import AccessRefused
from src.owner_ids import account_id_of

#: What a request can be.
STATES = ("open", "approved", "changes", "withdrawn")
VERDICTS = {"approve": "approved", "changes": "changes"}
#: The most files one request names, and the longest note or answer.
FILES_MAX = 200
NOTE_MAX = 2000
#: The most requests open in one project at once.
OPEN_MAX = 200

NOT_SHARED = ("A review request goes to someone who can open this project, so share the "
              "project first.")
NOT_EDITOR = "Only the people who edit this project ask for a review of it."
NOT_THEIRS = "They can't open this project, so they can't review it. Share it with them first."


def _db():
    from core.database import SessionLocal
    return SessionLocal()


def _project(db, path: Any):
    from src import code_projects as CPJ
    row = CPJ.find_by_path(db, path)
    if row is None:
        raise AccessRefused(NOT_SHARED, 409)
    return row


def _role(db, row, user: Optional[str]) -> Optional[str]:
    from src import code_projects as CPJ
    return CPJ.role_of(db, row, user)


def _name(account_id: Optional[str]) -> str:
    return grants.name_of(account_id) or "Former member"


def link_for(path: str) -> str:
    """Where the inbox opens a request: the Code page at its project
    (`static/js/codePage.js`, `routeFor`)."""
    return "#/code/" + quote(path, safe="")


def _files(raw: Any) -> List[str]:
    if not isinstance(raw, list) or not raw:
        raise AccessRefused("Name the files to review.")
    out: List[str] = []
    for f in raw:
        p = posixpath.normpath(str(f or "").strip().lstrip("/")) if isinstance(f, str) else ""
        if not p or p == "." or p.startswith("../") or p == ".." or "\x00" in p:
            raise AccessRefused("Each file is a path inside the project.")
        if p not in out:
            out.append(p[:1000])
    if len(out) > FILES_MAX:
        raise AccessRefused(f"A review names up to {FILES_MAX} files.")
    return out


def _text(raw: Any, what: str) -> str:
    text = str(raw or "").strip()
    if len(text) > NOTE_MAX:
        raise AccessRefused(f"The {what} is up to {NOTE_MAX} characters.")
    return text


def _public(row, project, me: str) -> Dict[str, Any]:
    try:
        files = [f for f in json.loads(row.files or "[]") if isinstance(f, str)]
    except ValueError:
        files = []
    return {"id": row.id, "project": project.path if project is not None else None,
            "project_name": project.name if project is not None else "",
            "by": _name(row.requester_id), "reviewer": _name(row.reviewer_id),
            "mine": row.requester_id == me, "for_me": row.reviewer_id == me,
            "files": files, "note": row.note, "state": row.state, "answer": row.answer,
            "at": row.created_at.isoformat() + "Z" if row.created_at else None,
            "answered_at": row.answered_at.isoformat() + "Z" if row.answered_at else None}


def ask(user: Optional[str], project_path: Any, body: Dict[str, Any]) -> Dict[str, Any]:
    """Ask `body["reviewer"]` (a user name) to review `body["files"]`, with
    `body["note"]`. Answers the request."""
    from core.database import CodeReviewRequest
    from src import notifications
    me = account_id_of(user) if user else None
    if not me:
        raise AccessRefused("Sign in to ask for a review.", 401)
    db = _db()
    try:
        project = _project(db, project_path)
        role = _role(db, project, user)
        if role is None:
            raise AccessRefused("There is no such project.", 404)
        if role not in ("owner", "editor"):
            raise AccessRefused(NOT_EDITOR, 403)
        who = str(body.get("reviewer") or "").strip().lower()
        them = account_id_of(who) if who else None
        if not them:
            raise AccessRefused("Name the person to ask, by their user name.")
        if them == me:
            raise AccessRefused("Ask someone other than yourself.")
        if _role(db, project, who) is None:
            raise AccessRefused(NOT_THEIRS, 409)
        files, note = _files(body.get("files")), _text(body.get("note"), "note")
        n = (db.query(CodeReviewRequest).filter(CodeReviewRequest.project_id == project.id,
                                                CodeReviewRequest.state == "open").count())
        if n >= OPEN_MAX:
            raise AccessRefused("This project has as many open review requests as it takes. "
                                "Answer or withdraw some first.", 409)
        row = CodeReviewRequest(id=str(uuid.uuid4()), project_id=project.id, requester_id=me,
                                reviewer_id=them, files=json.dumps(files), note=note, state="open")
        db.add(row)
        many = f"{len(files)} files" if len(files) != 1 else files[0]
        notifications.queue(db, [them], kind="review", actor_id=me,
                            title=f"{user} asked you to review {many} in {project.name}",
                            body=note, link=link_for(project.path), subject=f"review:{row.id}")
        db.commit()
        return _public(row, project, me)
    finally:
        db.close()


def listed(user: Optional[str], project_path: Any) -> List[Dict[str, Any]]:
    """The requests in this project the caller made or was asked, newest
    first; nothing when they can no longer open it."""
    from sqlalchemy import or_
    from core.database import CodeReviewRequest
    me = account_id_of(user) if user else None
    if not me:
        return []
    db = _db()
    try:
        from src import code_projects as CPJ
        project = CPJ.find_by_path(db, project_path)
        if project is None or _role(db, project, user) is None:
            return []
        rows = (db.query(CodeReviewRequest)
                .filter(CodeReviewRequest.project_id == project.id,
                        or_(CodeReviewRequest.requester_id == me, CodeReviewRequest.reviewer_id == me))
                .order_by(CodeReviewRequest.created_at.desc()).limit(OPEN_MAX).all())
        return [_public(r, project, me) for r in rows]
    finally:
        db.close()


def _request(db, request_id: str):
    from core.database import CodeProject, CodeReviewRequest
    row = db.query(CodeReviewRequest).filter(CodeReviewRequest.id == str(request_id)).first()
    project = (db.query(CodeProject).filter(CodeProject.id == row.project_id).first()
               if row is not None else None)
    return row, project


def answer(user: Optional[str], request_id: str, body: Dict[str, Any]) -> Dict[str, Any]:
    """The reviewer's answer: `verdict` approve or changes, and words."""
    from src import notifications
    from core.database import utcnow_naive
    me = account_id_of(user) if user else None
    db = _db()
    try:
        row, project = _request(db, request_id)
        if row is None or project is None or row.reviewer_id != me or _role(db, project, user) is None:
            raise AccessRefused("There is no such review request.", 404)
        if row.state != "open":
            raise AccessRefused("This request has been answered or withdrawn already.", 409)
        verdict = VERDICTS.get(str(body.get("verdict") or "").strip().lower())
        if verdict is None:
            raise AccessRefused("“verdict” is approve or changes.")
        text = _text(body.get("text"), "answer")
        if verdict == "changes" and not text:
            raise AccessRefused("Say what to change.")
        row.state, row.answer, row.answered_at = verdict, text, utcnow_naive()
        said = "approved" if verdict == "approved" else "asked for changes to"
        notifications.queue(db, [row.requester_id], kind="review", actor_id=me,
                            title=f"{user} {said} your change in {project.name}",
                            body=text, link=link_for(project.path), subject=f"review:{row.id}")
        db.commit()
        return _public(row, project, me)
    finally:
        db.close()


def withdraw(user: Optional[str], request_id: str) -> Dict[str, Any]:
    """The asker takes back a request nobody has answered."""
    me = account_id_of(user) if user else None
    db = _db()
    try:
        row, project = _request(db, request_id)
        if row is None or project is None or row.requester_id != me:
            raise AccessRefused("There is no such review request.", 404)
        if row.state != "open":
            raise AccessRefused("This request has been answered or withdrawn already.", 409)
        row.state = "withdrawn"
        db.commit()
        return _public(row, project, me)
    finally:
        db.close()


# ── an account going away, and its export ──────────────────────────────────

def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """For a person's own export: every review they asked for or were asked,
    with the words on it."""
    from sqlalchemy import or_
    from core.database import CodeProject, CodeReviewRequest
    if not account_id:
        return []
    db = _db()
    try:
        rows = (db.query(CodeReviewRequest)
                .filter(or_(CodeReviewRequest.requester_id == account_id,
                            CodeReviewRequest.reviewer_id == account_id))
                .order_by(CodeReviewRequest.created_at).all())
        projects = {p.id: p for p in db.query(CodeProject).filter(
            CodeProject.id.in_({r.project_id for r in rows})).all()} if rows else {}
        return [_public(r, projects.get(r.project_id), account_id) for r in rows]
    finally:
        db.close()
