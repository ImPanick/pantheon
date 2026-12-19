# SPDX-License-Identifier: AGPL-3.0-or-later
"""Alerts in (`B2598`, `src/telemetry_alerts.py`).

`POST /api/telemetry/alerts/incoming` takes the Alertmanager webhook body,
which Alertmanager and Grafana's webhook contact point both send, from an API
token holding `alerts:write`. `GET /api/telemetry/alerts` is what Settings →
Telemetry → Alerts shows: what is firing, the newest changes, and the last
watch round. Admin only: it is every host's alerts.
"""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, PlainTextResponse

from core.middleware import require_admin


def setup_telemetry_alert_routes(auth_manager=None) -> APIRouter:
    router = APIRouter(prefix="/api/telemetry", tags=["telemetry"])

    @router.post("/alerts/incoming")
    async def receive_alerts(request: Request):
        from src import telemetry_alerts as A
        try:
            token_id, token_name = await asyncio.to_thread(A.check_sender, request.state)
            try:
                body = await request.json()
            except Exception:  # noqa: BLE001 — not JSON is refused in words
                raise A.Refused(400, "Send the Alertmanager webhook body as JSON.")
            counts = await A.receive_webhook(body, token_id, token_name, auth_manager)
        except A.Refused as no:
            return PlainTextResponse(no.sentence, status_code=no.status)
        return JSONResponse(counts)

    @router.get("/alerts")
    async def telemetry_alerts_status(request: Request):
        require_admin(request)
        from src import telemetry_alerts as A
        return await asyncio.to_thread(A.status)

    return router
