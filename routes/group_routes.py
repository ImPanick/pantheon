# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2553`: groups of people.

    GET    /api/groups                        the asker's groups (?all=1: every group, admins)
    POST   /api/groups                        make one {name, description}
    GET    /api/groups/{id}                   a group page: who is in it, and who was
    PATCH  /api/groups/{id}                   rename, describe, archive or restore
    POST   /api/groups/{id}/members           add someone {username, role}
    PATCH  /api/groups/{id}/members/{name}    change their role {role}
    DELETE /api/groups/{id}/members/{name}    take them out, or leave

`B2568`, the group's library (`src/group_library.py`):

    GET    /api/groups/{id}/library                what it holds, as the asker sees it
    GET    /api/groups/library/offerable           the asker's own agents, skills and workflows
    POST   /api/groups/{id}/library                offer one {kind, ref}
    POST   /api/groups/{id}/library/{item}/approve an owner or manager approves {note}
    POST   /api/groups/{id}/library/{item}/decline or declines {note}
    POST   /api/groups/{id}/library/{item}/take    a copy of a skill or workflow {tz}
    DELETE /api/groups/{id}/library/{item}         withdraw it, or take it out

Team collaboration plan, phase 2. The rules are in `src/groups.py`; a group
answers 404 to anyone who is neither in it nor an admin, and every change is a
row of the hash-chained access audit.
"""
from __future__ import annotations

import asyncio
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from core.middleware import require_admin
from src import group_library, groups
from src.auth_helpers import require_user


class GroupCreate(BaseModel):
    name: str
    description: Optional[str] = None


class GroupChange(BaseModel):
    name: Optional[str] = None
    description: Optional[str] = None
    archived: Optional[bool] = None
    budget_tokens: Optional[int] = None    # `B2556`: an admin's; null with the key sent clears it


class MemberAdd(BaseModel):
    username: str
    role: str = "member"


class MemberRole(BaseModel):
    role: str


class LibraryOffer(BaseModel):
    kind: str
    ref: str


class LibraryNote(BaseModel):
    note: Optional[str] = None


class LibraryTake(BaseModel):
    tz: Optional[str] = None


def _as_admin(request: Request) -> bool:
    """Whether the asker may act on a group as an admin. `require_admin`
    decides; a refusal here only means "not as an admin", so every group
    route still answers its members (`B1130`'s shape)."""
    try:
        require_admin(request)
        return True
    except HTTPException:
        return False


async def _run(fn, *args, **kwargs):
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except groups.GroupRefused as e:
        raise HTTPException(e.status, e.sentence)


def setup_group_routes(auth_manager) -> APIRouter:
    router = APIRouter(prefix="/api/groups", tags=["groups"])

    @router.get("")
    async def list_groups(request: Request, all: bool = False,
                          user: str = Depends(require_user)):
        admin = _as_admin(request)
        found = await _run(groups.list_for, auth_manager, user, everything=all, as_admin=admin)
        return {"groups": found, "can_create": groups.may_create(auth_manager, user),
                "is_admin": admin}

    @router.post("")
    async def create_group(body: GroupCreate, user: str = Depends(require_user)):
        return await _run(groups.create, auth_manager, user, body.name, body.description)

    @router.get("/library/offerable")
    async def library_offerable(user: str = Depends(require_user)):
        return await _run(group_library.offerable, user)

    @router.get("/{group_id}")
    async def read_group(group_id: str, request: Request, user: str = Depends(require_user)):
        return await _run(groups.view, auth_manager, user, group_id, as_admin=_as_admin(request))

    @router.patch("/{group_id}")
    async def change_group(group_id: str, body: GroupChange, request: Request,
                           user: str = Depends(require_user)):
        budget = body.budget_tokens if "budget_tokens" in body.model_fields_set else "unset"
        return await _run(groups.update, auth_manager, user, group_id, name=body.name,
                          description=body.description, archived=body.archived,
                          budget_tokens=budget, as_admin=_as_admin(request))

    @router.post("/{group_id}/members")
    async def add_member(group_id: str, body: MemberAdd, request: Request,
                         user: str = Depends(require_user)):
        return await _run(groups.add_member, auth_manager, user, group_id, body.username,
                          body.role, as_admin=_as_admin(request))

    @router.patch("/{group_id}/members/{username}")
    async def set_role(group_id: str, username: str, body: MemberRole, request: Request,
                       user: str = Depends(require_user)):
        return await _run(groups.set_role, auth_manager, user, group_id, username, body.role,
                          as_admin=_as_admin(request))

    @router.delete("/{group_id}/members/{username}")
    async def remove_member(group_id: str, username: str, request: Request,
                            user: str = Depends(require_user)):
        return await _run(groups.remove_member, auth_manager, user, group_id, username,
                          as_admin=_as_admin(request))

    # ── `B2568`: the group's library ────────────────────────────────────────

    @router.get("/{group_id}/library")
    async def read_library(group_id: str, request: Request, user: str = Depends(require_user)):
        return await _run(group_library.listing, auth_manager, user, group_id, as_admin=_as_admin(request))

    @router.post("/{group_id}/library")
    async def offer_to_library(group_id: str, body: LibraryOffer, request: Request,
                               user: str = Depends(require_user)):
        return await _run(group_library.propose, auth_manager, user, group_id, body.kind, body.ref,
                          as_admin=_as_admin(request))

    @router.post("/{group_id}/library/{item_id}/approve")
    async def approve_offer(group_id: str, item_id: str, body: LibraryNote, request: Request,
                            user: str = Depends(require_user)):
        return await _run(group_library.decide, auth_manager, user, group_id, item_id, True, body.note,
                          as_admin=_as_admin(request))

    @router.post("/{group_id}/library/{item_id}/decline")
    async def decline_offer(group_id: str, item_id: str, body: LibraryNote, request: Request,
                            user: str = Depends(require_user)):
        return await _run(group_library.decide, auth_manager, user, group_id, item_id, False, body.note,
                          as_admin=_as_admin(request))

    @router.post("/{group_id}/library/{item_id}/take")
    async def take_from_library(group_id: str, item_id: str, body: LibraryTake, request: Request,
                                user: str = Depends(require_user)):
        return await _run(group_library.take, auth_manager, user, group_id, item_id, tz=body.tz,
                          as_admin=_as_admin(request))

    @router.delete("/{group_id}/library/{item_id}")
    async def remove_from_library(group_id: str, item_id: str, request: Request,
                                  user: str = Depends(require_user)):
        return await _run(group_library.remove, auth_manager, user, group_id, item_id,
                          as_admin=_as_admin(request))

    return router
