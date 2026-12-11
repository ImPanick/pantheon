# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2552`: the people directory.

    GET /api/people?q=&limit=   everyone the asker may list, with what they may see

Team collaboration plan, phase 1. The pickers that add a person to a board,
a design or a note ask here, so people are found by name, title or team rather
than by a username typed from memory. Each person comes back with only the
fields their own visibility shows the asker (`src/profiles.card`). An admin can
narrow the directory to the people each asker shares a group with (`B2553`),
or turn it off; then it answers only admins, and the pickers take a typed
username as before.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request

from core.middleware import require_admin

from src.auth_helpers import require_user
from src.profiles import directory


def setup_people_routes(auth_manager) -> APIRouter:
    router = APIRouter(prefix="/api", tags=["people"])

    @router.get("/people")
    async def list_people(request: Request, q: str = "", limit: int = 50,
                          user: str = Depends(require_user)):
        # An admin sees past the directory setting; the gate decides which,
        # it does not refuse (`B1130`'s shape, so rule C's count holds).
        try:
            require_admin(request)
            is_admin = True
        except HTTPException:
            is_admin = False
        policy = auth_manager.profile_policy
        if policy.get("directory") == "off" and not is_admin:
            raise HTTPException(403, "An admin has turned the people directory off. "
                                     "Type the person's username instead.")
        people = await asyncio.to_thread(
            directory, auth_manager.users, viewer=user, viewer_is_admin=is_admin,
            policy=policy, query=q[:200], limit=limit)
        return {"people": people, "directory": policy.get("directory")}

    return router
