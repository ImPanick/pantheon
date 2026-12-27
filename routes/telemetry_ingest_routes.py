# SPDX-License-Identifier: AGPL-3.0-or-later
"""The two doors telemetry is pushed through (`B2597`, `src/telemetry_receive.py`).

`POST /api/v1/write` (Prometheus remote_write) and `POST /v1/metrics`
(OTLP/HTTP), each needing an API token with `metrics:write` and Receive on,
each handing the raw body to the bundled Prometheus. The paths are the ones
every sender already defaults to, so a sender's config names Pantheon's
address and a token and nothing Pantheon-shaped.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import PlainTextResponse, Response


def setup_telemetry_ingest_routes() -> APIRouter:
    router = APIRouter(tags=["telemetry"])

    async def _door(door: str, request: Request) -> Response:
        from src import telemetry_receive as R
        try:
            token_id = R.check(request.state, request.headers.get("content-length"))
            body = await R.read_body(request)
            status, content, media = await R.forward(door, body, dict(request.headers), token_id)
        except R.Refused as no:
            return PlainTextResponse(no.sentence, status_code=no.status)
        return Response(content=content, status_code=status, media_type=media)

    @router.post("/api/v1/write")
    async def receive_remote_write(request: Request):
        return await _door("/api/v1/write", request)

    @router.post("/v1/metrics")
    async def receive_otlp_metrics(request: Request):
        return await _door("/v1/metrics", request)

    return router
