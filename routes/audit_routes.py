# SPDX-License-Identifier: AGPL-3.0-or-later
"""The audit trail, an admin's: read it, check it, send it on (`B2745`, `B2747`).

    GET    /api/admin/audit/trail                 the newest rows of all four trails, filtered
    GET    /api/admin/audit/trail.csv             the same as CSV, with whether each chain holds
    GET    /api/admin/audit/health                whether each chain holds, and how long rows are kept
    GET    /api/admin/audit/destinations          where the trail is sent, and how far each has got
    POST   /api/admin/audit/destinations          add one
    PATCH  /api/admin/audit/destinations/{id}     change one, or start it over {start: all|now}
    DELETE /api/admin/audit/destinations/{id}     forget one and its credential
    POST   /api/admin/audit/destinations/test     send a test event, saved or as typed {id?, …}

A superuser's, all of it: the trail names every account, and whoever decides
where it is sent decides who has the only copy the person being audited
cannot reach. Changing a destination needs the admin themselves, not their
assistant: a page the assistant read must not be able to turn the forwarding
off. The credential is written and never read back.
"""
from __future__ import annotations

import asyncio
import csv
import io
import json
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response

from core.middleware import require_admin
from src import audit_chain
from src import audit_forward as forward
from src.access import _cell as _csv_cell
from src.auth_helpers import get_current_user, only_a_person_can, request_is_a_person

_COLUMNS = ("id", "ts", "kind", "action", "outcome", "actor", "subject", "detail", "row_hash")


def _kinds(raw: str) -> Optional[List[str]]:
    wanted = [k for k in (raw or "").split(",") if k]
    if any(k not in audit_chain.KINDS for k in wanted):
        raise HTTPException(400, f"A trail is one of {', '.join(audit_chain.KINDS)}.")
    return wanted or None


def _cell(value: Any) -> str:
    """A CSV cell a spreadsheet will not run, a map as JSON."""
    return _csv_cell(json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value)


async def _body(request: Request) -> Dict[str, Any]:
    try:
        body = await request.json()
    except ValueError:
        body = None
    if not isinstance(body, dict):
        raise HTTPException(400, "Send the destination as a JSON object.")
    return body


def _the_admin(request: Request) -> str:
    require_admin(request)
    if not request_is_a_person(request):
        raise HTTPException(403, only_a_person_can("change where the audit trail is sent"))
    return get_current_user(request)


async def _record(request: Request, action: str, name: str, detail: Dict[str, Any]) -> None:
    """The change by the destination's name, in the trail it is about."""
    from src import audit_context
    from src.events import record_admin_audit
    who = audit_context.now()
    if who is not None and who.ip:
        detail = {**detail, "ip": who.ip}
    if await asyncio.to_thread(record_admin_audit, action, actor=get_current_user(request),
                               subject=name, via=audit_context.BROWSER, detail=detail):
        audit_context.mark_recorded()


def setup_audit_routes() -> APIRouter:
    router = APIRouter(prefix="/api/admin/audit", tags=["audit"])

    @router.get("/trail")
    def trail(request: Request, kinds: str = "", outcome: str = "all", party: str = "",
              limit: int = 100) -> Dict[str, Any]:
        require_admin(request)
        from src.events import audit_trail
        return {"rows": audit_trail(kinds=_kinds(kinds), outcome=outcome, party=party,
                                    limit=min(limit, 1000))}

    @router.get("/trail.csv")
    def trail_csv(request: Request, kinds: str = "", outcome: str = "all", party: str = "") -> Response:
        require_admin(request)
        from src.events import audit_trail
        wanted = _kinds(kinds)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(_COLUMNS)
        for row in audit_trail(kinds=wanted, outcome=outcome, party=party, limit=100_000):
            w.writerow([_cell(row[c]) for c in _COLUMNS])
        checks = {k: audit_chain.verify(k) for k in (wanted or audit_chain.KINDS)}
        chains = "; ".join(f"{k} " + ("intact" if c["ok"] else f"broken at row {c['broken_at']}")
                           for k, c in checks.items())
        return Response(out.getvalue(), media_type="text/csv", headers={
            "Content-Disposition": 'attachment; filename="pantheon-audit-trail.csv"',
            "X-Audit-Chain": chains})

    @router.get("/health")
    def health(request: Request) -> Dict[str, Any]:
        require_admin(request)
        from src.events import ADMIN_AUDIT_DAYS, _auth_retention_days, _retention_days
        return {"chains": audit_chain.verify_all(), "kept_days": {
            audit_chain.AUTH: _auth_retention_days(_retention_days()),
            audit_chain.ADMIN: ADMIN_AUDIT_DAYS, audit_chain.ACCESS: ADMIN_AUDIT_DAYS,
            audit_chain.LABEL: None}}

    @router.get("/destinations")
    def destinations(request: Request) -> Dict[str, Any]:
        require_admin(request)
        return {"destinations": forward.list_destinations()}

    @router.post("/destinations")
    async def add(request: Request) -> Dict[str, Any]:
        _the_admin(request)
        body = await _body(request)
        try:
            saved = await asyncio.to_thread(forward.save, body)
        except forward.ForwardError as e:
            raise HTTPException(400, str(e))
        await _record(request, "audit_destination_add", saved["name"],
                      {"sort": saved["kind"], "to": saved["address"], "on": saved["enabled"]})
        return {"destination": saved}

    @router.post("/destinations/test")
    async def send_test(request: Request) -> Dict[str, Any]:
        _the_admin(request)
        body = await _body(request)
        try:
            return await forward.test(body, str(body.get("id") or "") or None)
        except forward.ForwardError as e:
            raise HTTPException(400, str(e))

    @router.patch("/destinations/{destination_id}")
    async def change(destination_id: str, request: Request) -> Dict[str, Any]:
        _the_admin(request)
        body = await _body(request)
        try:
            saved = await asyncio.to_thread(forward.save, body, destination_id)
        except forward.ForwardError as e:
            raise HTTPException(400, str(e))
        await _record(request, "audit_destination_change", saved["name"],
                      {"sort": saved["kind"], "to": saved["address"], "on": saved["enabled"],
                       **({"started over": str(body["start"])[:10]} if body.get("start") else {})})
        return {"destination": saved}

    @router.delete("/destinations/{destination_id}")
    async def forget(destination_id: str, request: Request) -> Dict[str, Any]:
        _the_admin(request)
        name = await asyncio.to_thread(forward.delete, destination_id)
        if name is None:
            raise HTTPException(404, "That destination is not here any more.")
        await _record(request, "audit_destination_remove", name, {})
        return {"ok": True}

    return router
