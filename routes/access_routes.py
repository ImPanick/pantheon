# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2554`: the access review, an admin's.

    GET    /api/admin/access                  every live share (what, whose, to whom, role, since,
                                              until) and whether the audit's chain holds
    GET    /api/admin/access/audit.csv        the access audit as CSV, with whether its chain holds
    PUT    /api/admin/access/{id}/expiry      make a share end at a time {expires_at}, or never (null)
    DELETE /api/admin/access/{id}             take a share back

Team collaboration plan, phase 3. Every share on this Pantheon is a grant
(`src/access.py`); this is where an admin sees who can reach what and ends
what should not last. Each change is a row of the hash-chained access audit,
marked as an admin's.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel

from core.database import SessionLocal
from core.middleware import require_admin
from src import access as grants
from src.auth_helpers import get_current_user


class Expiry(BaseModel):
    expires_at: Optional[str] = None


def _when(raw: Optional[str]) -> Optional[datetime]:
    """An ISO time, or a date, as naive UTC; None for never."""
    text = (raw or "").strip()
    if not text:
        return None
    try:
        when = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        raise HTTPException(400, "An end is a date and time, like 2027-01-31T17:00Z.")
    if when.tzinfo is not None:
        when = when.astimezone(timezone.utc).replace(tzinfo=None)
    return when


def setup_access_routes(auth_manager) -> APIRouter:
    router = APIRouter(prefix="/api/admin/access", tags=["access"])

    @router.get("")
    def review(request: Request):
        require_admin(request)
        from src.events import verify_access_audit
        db = SessionLocal()
        try:
            return {"grants": grants.review(db, auth=auth_manager), "audit": verify_access_audit()}
        finally:
            db.close()

    @router.get("/audit.csv")
    def audit_csv(request: Request):
        require_admin(request)
        from src.events import verify_access_audit
        check = verify_access_audit()
        return Response(grants.audit_csv(), media_type="text/csv",
                        headers={"Content-Disposition": 'attachment; filename="pantheon-access-audit.csv"',
                                 "X-Audit-Chain": "intact" if check["ok"] else f"broken at row {check['broken_at']}"})

    @router.put("/{grant_id}/expiry")
    def set_expiry(grant_id: str, body: Expiry, request: Request):
        require_admin(request)
        when = _when(body.expires_at)
        db = SessionLocal()
        try:
            row = grants.live_grant(db, grant_id)
            if row is None:
                raise HTTPException(404, "There is no such share, or it has ended.")
            try:
                grants.set_expiry(db, row, when, by=get_current_user(request), auth=auth_manager)
            except grants.GrantRefused as e:
                raise HTTPException(e.status, e.sentence)
            db.commit()
            return {"grant": grants.public_grant(row)}
        finally:
            db.close()

    @router.delete("/{grant_id}")
    def revoke(grant_id: str, request: Request):
        require_admin(request)
        db = SessionLocal()
        try:
            row = grants.live_grant(db, grant_id)
            if row is None:
                raise HTTPException(404, "There is no such share, or it has ended.")
            grants.take_back(db, row, by=get_current_user(request), as_admin=True, auth=auth_manager)
            db.commit()
            return {"ok": True}
        finally:
            db.close()

    return router
