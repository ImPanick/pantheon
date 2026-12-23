# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Host access: the hosts Apollo may reach (`B2660`, `src/hosts.py`).

Every database read and write is handed to a thread (`B1598`). A signed-in
person holding `can_use_hosts` sets up and changes their own hosts; an admin
sees and changes every host and may give one to a person or a group. A host
carries a credential, so a token goes in once and never comes back out — the
list says only that one is set — and a blank one on an edit keeps the one
already there. A bearer token is refused: a host is set up by a person at a
screen, not by a script holding a token.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any, Dict

from fastapi import APIRouter, HTTPException, Request

from core.middleware import require_admin

logger = logging.getLogger(__name__)


def setup_host_routes() -> APIRouter:
    router = APIRouter(prefix="/api/hosts", tags=["hosts"])

    async def _body(request: Request) -> Dict[str, Any]:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001 — not JSON is a refusal, said plainly
            raise HTTPException(400, "Send the host as JSON.")
        if not isinstance(data, dict):
            raise HTTPException(400, "Send the host as JSON.")
        return data

    def _as_admin(request: Request) -> bool:
        """Whether the asker acts as an admin here. `require_admin` decides;
        a refusal only means "not as an admin" (`group_routes._as_admin`)."""
        try:
            require_admin(request)
            return True
        except HTTPException:
            return False

    async def _person(request: Request):
        """The signed-in person, holding `can_use_hosts`; and whether an admin."""
        from src.auth_helpers import get_current_user
        from src import hosts as H
        if getattr(request.state, "api_token", False):
            raise HTTPException(403, "Hosts are set up by a signed-in person, not a token.")
        person = get_current_user(request)
        if not person:
            raise HTTPException(401, "Sign in first.")
        if not await asyncio.to_thread(H.may_use, person):
            raise HTTPException(403, "This account may not reach hosts. An admin allows it in "
                                     "Settings → Users (“Reach hosts”).")
        return person, _as_admin(request)

    async def _mine(host_id: str, person: str, admin: bool) -> Dict[str, Any]:
        """The host, when this person may change it: an admin any but the
        local one; anyone else only a host they own."""
        from src import hosts as H
        if host_id == H.LOCAL_ID:
            raise HTTPException(400, "This host is the network agent in Settings → Networks; change it there.")
        host = await asyncio.to_thread(H.load, host_id)
        if host is None or not (admin or (host.get("owner") or "").lower() == person.lower()):
            raise HTTPException(404, "That host is not here any more.")
        return host

    def _ownership(data: Dict[str, Any], person: str, admin: bool) -> Dict[str, Any]:
        """Anyone but an admin sets up hosts of their own; an admin may give a
        host to a person or a group."""
        if not admin:
            data = dict(data)
            data.pop("group_id", None)
            data["owner"] = person
        return data

    @router.get("")
    async def list_hosts(request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        hosts = await asyncio.to_thread(H.list_hosts, person, admin=admin)
        return {"hosts": [{k: v for k, v in h.items() if k != "secret"} for h in hosts],
                "backends": list(H.BACKENDS), "admin": admin}

    @router.post("")
    async def add_host(request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        data = _ownership(await _body(request), person, admin)
        try:
            saved = await asyncio.to_thread(H.save_host, data)
        except H.HostError as exc:
            raise HTTPException(400, str(exc))
        logger.info("host %r set up by %s (%s)", saved["name"], person, saved["backend"])
        return {"host": saved}

    @router.patch("/{host_id}")
    async def edit_host(host_id: str, request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        await _mine(host_id, person, admin)
        data = _ownership(await _body(request), person, admin)
        try:
            saved = await asyncio.to_thread(H.save_host, data, host_id)
        except H.HostError as exc:
            raise HTTPException(400, str(exc))
        return {"host": saved}

    @router.delete("/{host_id}")
    async def remove_host(host_id: str, request: Request):
        from src import hosts as H
        person, admin = await _person(request)
        await _mine(host_id, person, admin)
        removed = await asyncio.to_thread(H.delete_host, host_id)
        if not removed:
            raise HTTPException(404, "That host is not here any more.")
        logger.info("host %s removed by %s", host_id, person)
        return {"removed": True}

    @router.post("/{host_id}/test")
    async def test_host(host_id: str, request: Request):
        """Asks the host which questions it answers, with its stored
        credential, from this server, at the owner's own address."""
        from src import hosts as H
        person, admin = await _person(request)
        host = await asyncio.to_thread(H.load, host_id)
        if host is None or not await asyncio.to_thread(H.reaches, host, person, admin=admin):
            raise HTTPException(404, "That host is not here any more.")
        result = await H.verbs(host)
        if result.get("error"):
            return {"ok": False, "sentence": f"“{host['name']}” did not answer: {result['error']}"}
        count = len(result.get("verbs") or [])
        return {"ok": True, "sentence": f"“{host['name']}” answers {count} diagnose questions.",
                "verbs": result.get("verbs") or []}

    return router
