# SPDX-License-Identifier: AGPL-3.0-or-later
"""Settings → Telemetry: the Prometheus and Grafana sources an admin links for
the agent's `telemetry` tool (`B2595`, `src/telemetry_sources.py`).

Every database read and write is handed to a thread (`B1598`). Admin only,
every route: a source carries a credential, and credentials are
the `superuser` tier (`.pantheon/P11-AUTH-MAP.md`), never the operator's. A
secret goes in once and never comes back out — the list says only that one is
set — and a blank secret on an edit keeps the one already there.
"""
from __future__ import annotations

import asyncio
import logging

from fastapi import APIRouter, HTTPException, Request

from core.middleware import require_admin

logger = logging.getLogger(__name__)


def setup_telemetry_routes() -> APIRouter:
    router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])

    async def _body(request: Request) -> dict:
        try:
            data = await request.json()
        except Exception:  # noqa: BLE001 — not JSON is a refusal, said plainly
            raise HTTPException(400, "Send the source as JSON.")
        if not isinstance(data, dict):
            raise HTTPException(400, "Send the source as JSON.")
        return data

    @router.get("/sources")
    async def list_telemetry_sources(request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        return {"sources": await asyncio.to_thread(T.list_sources), "kinds": list(T.KINDS), "auths": list(T.AUTHS)}

    @router.post("/sources")
    async def add_telemetry_source(request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        data = await _body(request)
        try:
            saved = await asyncio.to_thread(T.save_source, data)
        except T.TelemetryError as exc:
            raise HTTPException(400, str(exc))
        logger.info("telemetry source %r linked (%s)", saved["name"], saved["kind"])
        return {"source": saved}

    @router.patch("/sources/{source_id}")
    async def edit_telemetry_source(source_id: str, request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        data = await _body(request)
        try:
            saved = await asyncio.to_thread(T.save_source, data, source_id)
        except T.TelemetryError as exc:
            raise HTTPException(400, str(exc))
        return {"source": saved}

    @router.delete("/sources/{source_id}")
    async def remove_telemetry_source(source_id: str, request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        try:
            removed = await asyncio.to_thread(T.delete_source, source_id)
        except T.TelemetryError as exc:
            raise HTTPException(400, str(exc))
        if not removed:
            raise HTTPException(404, "That source is not here any more.")
        return {"removed": True}

    @router.post("/sources/{source_id}/test")
    async def test_telemetry_source(source_id: str, request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        source = await asyncio.to_thread(T._load, source_id)
        if source is None:
            raise HTTPException(404, "That source is not here any more.")
        return {"sentence": await T.test_source(source)}

    @router.get("/receive")
    async def telemetry_receive_status(request: Request):
        """`B2597`. The Receive card: on or off, whether the bundled store
        answers and what it keeps, and which tokens have pushed."""
        require_admin(request)
        from src import telemetry_receive as R
        return await R.status()

    return router
