# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2564` · A Code project shared with people and groups.

Team collaboration plan, phase 8 (the owner, 2026-12-11: *"Shared chats,
shared IDE access (on select repos/projects) etc…"*). A Code project was a
folder in one person's workstation, and nobody else could open it. Now its
owner shares it, the way a document is shared:

- **One project, not a machine.** Sharing moves the folder out of the owner's
  own projects folder into one of its own, `<projects root>/group/<slug>`
  (`workstation.protocol.SHARED_PROJECTS_DIR`), and records it here
  (`core.database.CodeProject`). The owner's own folder stays theirs alone.
- **Each person as themselves.** The folder is given to a Unix group of the
  people who edit it (the owner, and every live editor grant, a group's
  members as they are now), pushed to the workstation with `config`
  (`daemon_map`). Each editor reaches it from their own account: their own
  terminal, their own agents, their own git identity on each commit.
- **Viewers read.** A viewer's file reads go through the owner's account,
  and nothing that writes, runs or commits is theirs (`routes.code_routes`).
- **Grants.** `kind` "project", `ref` the project's id; viewer or editor.
  Grants, the resolver, the access audit and the access review are phase
  3's (`src/access.py`).

A workstation of a person's own on the VM backend holds only their own
projects folder; a shared project is on the machine several people share
(`workstation.vm`), so sharing asks that the owner works there.
"""
from __future__ import annotations

import asyncio
import logging
import posixpath
import re
import shlex
import uuid
from typing import Any, Dict, List, Optional, Tuple

from src import access as grants
from src.design_access import AccessRefused
from src.owner_ids import account_id_of

logger = logging.getLogger(__name__)

KIND = "project"
ROLES = ("viewer", "editor")
SHARES_MAX = 50
#: A grant's role, as the Code page reads it: a commenter reads, a manager edits.
_AS = {"viewer": "viewer", "commenter": "viewer", "editor": "editor", "manager": "editor",
       "owner": "owner"}

NOT_YOURS = ("That folder is not one of yours in your workstation: your home or your projects "
             "folder, and not a private one like .ssh.")
READ_ONLY = ("You can read this project, and only the people who edit it change it. Its owner "
             "can make you an editor.")
OWN_MACHINE = ("Your workstation is a machine of your own, which holds only your own projects "
               "folder. A shared project lives on the machine several people share; an admin "
               "can place you there in Admin > Workstation.")
NOT_MOUNTED = ("Sharing a project needs Pantheon's projects folder mounted in the workstation, and "
               "nothing is mounted there. An admin mounts it (Pantheon's docker-compose.yml "
               "mounts it as /projects).")
ALREADY = "This project is shared already."


def _protocol():
    from workstation import protocol as P
    return P


def slug_for(name: str, project_id: str) -> str:
    """The folder's name: readable, and never another project's."""
    base = re.sub(r"[^a-z0-9]+", "-", (name or "").lower()).strip("-")[:20].strip("-") or "project"
    return f"{base}-{project_id.replace('-', '')[:8]}"


def owner_name(row) -> Optional[str]:
    return grants.name_of(row.owner_id)


def find_by_path(db, path: Any):
    """The shared project a path is in, or None: matched by its slug, then
    held to the path the project was recorded at, so a folder that only looks
    like one (`…/group/<slug>` inside someone's own folder) is not one."""
    from core.database import CodeProject
    if not isinstance(path, str):
        return None
    P = _protocol()
    text = posixpath.normpath(path.strip()) if path.strip() else ""
    m = re.search(rf"/{re.escape(P.SHARED_PROJECTS_DIR)}/([a-z0-9-]{{1,20}}-[0-9a-f]{{8}})(?:/|$)", text)
    if not m:
        return None
    row = db.query(CodeProject).filter(CodeProject.slug == m.group(1)).first()
    if row is None or not (text == row.path or text.startswith(row.path + "/")):
        return None
    return row


def role_of(db, row, user: Optional[str]) -> Optional[str]:
    """`owner`, `editor`, `viewer`, or None for someone it isn't shared with."""
    me = account_id_of(user) if user else None
    if not me:
        return None
    return _AS.get(grants.resolve(db, me, KIND, row.id, owner_id=row.owner_id) or "")


def opened(user: Optional[str], project: Any) -> Optional[Tuple[Dict[str, Any], Optional[str]]]:
    """For `_place`: `(project, role)` when `project` is in a shared project,
    else None. The role is asked on every request, never cached, so a share
    taken back stops at once."""
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        row = find_by_path(db, project)
        if row is None:
            return None
        return ({"id": row.id, "path": row.path, "owner": owner_name(row), "name": row.name},
                role_of(db, row, user))
    finally:
        db.close()


def _editors(db, row) -> List[str]:
    """Account ids of the people who edit a project, its owner first."""
    from core.database import Grant
    out = [row.owner_id]
    for g in grants.live(grants._item(db.query(Grant), Grant, KIND, row.id, row.owner_id), Grant).all():
        if _AS.get(g.role) != "editor":
            continue
        if g.principal_kind == "account":
            out.append(g.principal_id)
        elif g.principal_kind == "group":
            out.extend(grants._members_now(db, g.principal_id))
    return list(dict.fromkeys(out))


def daemon_map(db=None) -> Dict[str, List[str]]:
    """`config`'s `shared_projects`: each project's slug and the workstation
    accounts of the people who edit it, its owner first."""
    from core.database import CodeProject, SessionLocal
    from src.workstation_access import account_of
    own = db is None
    db = db or SessionLocal()
    try:
        out: Dict[str, List[str]] = {}
        for row in db.query(CodeProject).order_by(CodeProject.slug).all():
            accounts = []
            for account_id in _editors(db, row):
                name = grants.name_of(account_id)
                if name:
                    accounts.append(account_of(name))
            if accounts and accounts[0] == account_of(owner_name(row)):
                out[row.slug] = list(dict.fromkeys(accounts))
        return out
    finally:
        if own:
            db.close()


def room_of(path: Any) -> Optional[str]:
    """`B2565`. Where people meet over a path: `project:<id>` when it is in a
    shared project, so every editor of it reaches one live document and one
    hold on each file; None for anyone's own project (keyed by their account,
    as before). Cheap for a path that isn't one: no database unless the path
    names a shared folder."""
    from core.database import SessionLocal
    if not isinstance(path, str) or f"/{_protocol().SHARED_PROJECTS_DIR}/" not in path:
        return None
    db = SessionLocal()
    try:
        row = find_by_path(db, path)
        return f"project:{row.id}" if row is not None else None
    finally:
        db.close()


def rooms_of(account: Optional[str]) -> List[str]:
    """`B2565`. The rooms of the shared projects a workstation account edits:
    what an agent of theirs holds and merges into, beside their own."""
    from core.database import CodeProject, SessionLocal
    if not account:
        return []
    db = SessionLocal()
    try:
        ids = {r.slug: r.id for r in db.query(CodeProject.slug, CodeProject.id).all()}
        return [f"project:{ids[slug]}" for slug, accounts in daemon_map(db).items()
                if account in accounts and slug in ids]
    finally:
        db.close()


def wanted() -> Optional[Dict[str, List[str]]]:
    """`daemon_map`, or None when the database can't say: a workstation
    keeps the map it has rather than lose every shared project."""
    try:
        return daemon_map()
    except Exception:  # noqa: BLE001 — the workstation still works without it
        logger.warning("Who edits the shared Code projects could not be read", exc_info=True)
        return None


def mine_and_shared(db, user: Optional[str]) -> List[Dict[str, Any]]:
    """Every shared project the caller owns or can open, by name."""
    from core.database import CodeProject
    me = account_id_of(user) if user else None
    if not me:
        return []
    out = []
    for row in db.query(CodeProject).order_by(CodeProject.name).all():
        role = role_of(db, row, user)
        if role:
            out.append({"id": row.id, "name": row.name, "path": row.path, "role": role,
                        "owner": owner_name(row) or "Former member"})
    return out


def _clean_role(raw: Any) -> str:
    role = str(raw or "viewer").strip().lower()
    if role not in ROLES:
        raise AccessRefused("“role” is viewer or editor.")
    return role


def _owned(db, user: Optional[str], project_id: str):
    from core.database import CodeProject
    row = db.query(CodeProject).filter(CodeProject.id == str(project_id)).first()
    role = role_of(db, row, user) if row is not None else None
    if role is None:
        raise AccessRefused("There is no such project.", 404)
    if role != "owner":
        raise AccessRefused("Only the project's owner shares it.", 403)
    return row


def share(db, user: Optional[str], project_id: str, body: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Share with a person or a group, or change their role. The owner's
    only. Adds the row; the caller commits."""
    row = _owned(db, user, project_id)
    try:
        kind, principal = grants.principal_of(user, body)
        grants.give(db, kind=KIND, ref=row.id, owner_id=row.owner_id, principal_kind=kind,
                    principal_id=principal, role=_clean_role(body.get("role")), by=user,
                    label=row.name[:120], cap=SHARES_MAX)
    except grants.GrantRefused as e:
        raise AccessRefused(e.sentence, e.status)
    db.flush()
    return shares(db, user, project_id)


def shares(db, user: Optional[str], project_id: str) -> List[Dict[str, Any]]:
    row = _owned(db, user, project_id)
    return grants.shares_on(db, KIND, row.id, owner_id=row.owner_id)


def unshare(db, user: Optional[str], project_id: str, share_id: str) -> None:
    row = _owned(db, user, project_id)
    g = grants.live_grant(db, share_id)
    if g is None or g.kind != KIND or g.ref != row.id or g.owner_id != row.owner_id:
        raise AccessRefused("There is no such share of this project.", 404)
    grants.take_back(db, g, by=user)


def forget_account(account_id: Optional[str]) -> int:
    """`B2566`. An erased account's shared projects stop being shared: their
    rows go (the grants on them went with `access.forget_account`), so no
    one reaches the folder through Pantheon and nothing names the person.
    The folder stays in the workstation, as their own projects folder does.
    Answers how many."""
    from core.database import CodeProject, SessionLocal
    if not account_id:
        return 0
    db = SessionLocal()
    try:
        n = db.query(CodeProject).filter(CodeProject.owner_id == account_id).delete()
        db.commit()
        return n
    finally:
        db.close()


def export_for(account_id: Optional[str]) -> List[Dict[str, Any]]:
    """`B2566`. For a person's own export: the projects they shared, where
    each is, and where it came from."""
    from core.database import CodeProject, SessionLocal
    if not account_id:
        return []
    db = SessionLocal()
    try:
        return [{"id": r.id, "name": r.name, "path": r.path, "moved_from": r.moved_from,
                 "at": r.created_at.isoformat() + "Z" if r.created_at else None}
                for r in db.query(CodeProject).filter(CodeProject.owner_id == account_id)
                .order_by(CodeProject.created_at).all()]
    finally:
        db.close()


# ── making a project shared ─────────────────────────────────────────────────

def _move_script(src: str, dst: str, group: str) -> str:
    """Moves what is in `src` into `dst` (made empty by the workstation),
    gives every file to the project's group and lets the group change it,
    then takes `src` away. `set -e` up to the move: a move that fails leaves
    the project where it was."""
    q, d, g = shlex.quote(src), shlex.quote(dst), shlex.quote(group)
    return (
        "set -e\n"
        f"cd {q}\n"
        "shopt -s dotglob nullglob\n"
        f"for f in *; do mv -- \"$f\" {d}/; done\n"
        "cd /\n"
        f"rmdir -- {q}\n"
        "set +e\n"
        f"if getent group {g} >/dev/null 2>&1; then\n"
        f"  chgrp -R -- {g} {d} 2>/dev/null || echo PANTHEON_GROUP_PARTLY\n"
        "fi\n"
        f"chmod -R g+rwX -- {d} 2>/dev/null\n"
        f"find {d} -type d -exec chmod g+s {{}} + 2>/dev/null\n"
        "exit 0\n")


async def make_shared(user: str, project: str, *, auth: Any = None) -> Dict[str, Any]:
    """Move the caller's own project into a shared folder and record it.
    Answers `{id, name, path, partly}`; `partly` when some file in it was not
    the owner's to give to the group (made by someone else, as with sudo)."""
    from core.database import CodeGoalBinding, CodeChildSession, CodeProject, SessionLocal
    from src.agent_tools.workstation_tools import vet_workspace
    from src.workstation_access import sync_config, workstation_for
    from src.workstation_client import WorkstationError
    P = _protocol()
    owner_id = account_id_of(user)
    if not owner_id:
        raise AccessRefused("Sign in to share a project.", 401)
    # `B1223`: each database step in a worker thread, the awaits on the loop.
    def taken() -> bool:
        db = SessionLocal()
        try:
            return find_by_path(db, project) is not None
        finally:
            db.close()

    if await asyncio.to_thread(taken):
        raise AccessRefused(ALREADY, 409)
    client, account = workstation_for(user, auth_manager=auth)
    daemon = await sync_config(client)
    where = ((daemon.get("placement") or {}).get("where") or {}).get(account)
    if where not in (None, P.SHARED_MACHINE):
        raise AccessRefused(OWN_MACHINE, 409)
    root = daemon.get("projects_root")
    if not isinstance(root, str) or not root.startswith("/") or daemon.get("projects_mounted") is not True:
        raise AccessRefused(NOT_MOUNTED, 409)
    src = await vet_workspace(user, project)
    if src is None:
        raise AccessRefused(NOT_YOURS, 404)
    project_id = str(uuid.uuid4())
    name = posixpath.basename(src.rstrip("/")) or "project"
    slug = slug_for(name, project_id)
    dst = posixpath.join(root, P.SHARED_PROJECTS_DIR, slug)
    def record() -> None:
        db = SessionLocal()
        try:
            db.add(CodeProject(id=project_id, slug=slug, name=name[:200], path=dst, moved_from=src,
                               owner_id=owner_id))
            db.commit()
        finally:
            db.close()

    def repoint() -> None:
        db = SessionLocal()
        try:
            # Where the owner's chats and goals said the project was, they now
            # say where it is.
            for model in (CodeChildSession, CodeGoalBinding):
                for r in db.query(model).filter(model.owner == user, model.workspace == src).all():
                    r.workspace = dst
            db.commit()
        finally:
            db.close()

    await asyncio.to_thread(record)
    try:
        await sync_config(client)   # the folder and its group, made empty
        got = await client.exec(account, _move_script(src, dst, P.shared_project_group(slug)),
                                timeout_s=600)
    except WorkstationError:
        await asyncio.to_thread(_forget, project_id)
        raise
    if got.get("exit_code") != 0:
        await asyncio.to_thread(_forget, project_id)
        raise AccessRefused("The project could not be moved into its shared folder, so it was "
                            "left where it was: " + (str(got.get("stderr") or "").strip()[:300]
                                                     or "the workstation gave no reason."), 409)
    await asyncio.to_thread(repoint)
    return {"id": project_id, "name": name, "path": dst,
            "partly": "PANTHEON_GROUP_PARTLY" in str(got.get("stdout") or "")}


def _forget(project_id: str) -> None:
    from core.database import CodeProject, SessionLocal
    db = SessionLocal()
    try:
        db.query(CodeProject).filter(CodeProject.id == project_id).delete()
        db.commit()
    finally:
        db.close()
