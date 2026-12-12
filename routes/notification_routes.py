# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2555`: each person's own inbox and how they hear about it.

    GET  /api/notifications            the newest of the person's notifications and how many are unread
    POST /api/notifications/read       mark some read {ids: [...]}, or all of them {all: true}
    GET  /api/notifications/settings   push, mail, quiet hours and muted kinds
    PUT  /api/notifications/settings   change any of those

Team collaboration plan, phase 4. Every route answers the signed-in person
about their own rows and nobody else's (`src/notifications.py` files a row
under its recipient's account id and every query here filters on it).
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from src import notifications
from src.auth_helpers import require_user
from src.owner_ids import account_id_of


class ReadIn(BaseModel):
    ids: Optional[List[str]] = None
    all: bool = False


def _me(user: str) -> str:
    account_id = account_id_of(user)
    if not account_id:
        raise HTTPException(401, "Sign in again: this session has no account.")
    return account_id


def setup_notification_routes() -> APIRouter:
    router = APIRouter(prefix="/api/notifications", tags=["notifications"])

    @router.get("")
    def inbox(unread: bool = False, user: str = Depends(require_user)) -> Dict[str, Any]:
        return notifications.inbox(_me(user), unread_only=unread)

    @router.post("/read")
    def read(body: ReadIn, user: str = Depends(require_user)) -> Dict[str, Any]:
        if not body.all and not body.ids:
            raise HTTPException(400, "Say which to mark read, or all.")
        marked = notifications.mark_read(_me(user), None if body.all else body.ids)
        return {"marked": marked, "unread": notifications.inbox(_me(user), unread_only=True)["unread"]}

    @router.get("/settings")
    def get_settings(user: str = Depends(require_user)) -> Dict[str, Any]:
        return notifications.settings_for(_me(user))

    @router.put("/settings")
    def put_settings(body: Dict[str, Any], user: str = Depends(require_user)) -> Dict[str, Any]:
        try:
            return notifications.save_settings(_me(user), body if isinstance(body, dict) else {})
        except notifications.SettingsRefused as e:
            raise HTTPException(400, str(e))

    return router
