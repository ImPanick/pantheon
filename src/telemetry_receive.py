# SPDX-License-Identifier: AGPL-3.0-or-later
"""Receiving telemetry: the two doors senders push through, and what the
Receive card says about them (`B2597`, phase 3 of the telemetry plan).

The owner, 2026-12-19: *"Making Pantheon able to receive prometheus/grafana
telemetry from various endpoints... pointed at pantheon"*, and on the plan,
*"Concur with 2"* — Pantheon in front, a bundled Prometheus behind it as the
store. So Pantheon does not decode a sample: it checks who is sending and
hands the bytes, untouched, to the store that already knows both formats.

  * `POST /api/v1/write` → the store's `/api/v1/write` (Prometheus
    remote_write 1.0 and 2.0: Prometheus, Grafana Alloy, vmagent, Telegraf's
    `prometheusremotewrite` serialiser).
  * `POST /v1/metrics` → the store's `/api/v1/otlp/v1/metrics` (OTLP/HTTP:
    the OpenTelemetry Collector, Alloy, any OTel SDK).

THE GATE, in order: Receive on (else 404, the door does not exist); an API
token (a browser session is not a sender); that token holding
`metrics:write`; the body under `MAX_BODY_BYTES`. The token is the sender's
whole identity, so one token per sender is the advice and revoking a box is
deleting its token. Label stamping per token (so one sender cannot write a
series under another's `instance`) is not done: on the owner's own network
the adversary it answers is nobody (`Law 17`), and it would mean decoding
and re-encoding every write.

The forward is paced like every outbound call (`FORBIDDEN.md` Part 2); the
store is a local host, so pacing adds no delay (`rate_limiter.LOCAL_POLICY`).
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SCOPE = "metrics:write"
MAX_BODY_BYTES = 32 * 1024 * 1024
FORWARD_TIMEOUT = 30.0          # under the app's 45 s request ceiling
DOORS = {
    "/api/v1/write": "/api/v1/write",
    "/v1/metrics": "/api/v1/otlp/v1/metrics",
}
_KEEP_HEADERS = ("content-type", "content-encoding", "x-prometheus-remote-write-version")

# token id -> what it last sent. In memory: a restart forgets, and the card
# says "nothing yet" until the next push, 15 seconds later on a default sender.
_lock = threading.Lock()
_senders: Dict[str, Dict[str, Any]] = {}


class Refused(Exception):
    def __init__(self, status: int, sentence: str):
        super().__init__(sentence)
        self.status = status
        self.sentence = sentence


def check(state: Any, content_length: Optional[str]) -> str:
    """The token id this push is from, or `Refused` with why not."""
    from src.telemetry_sources import receive_on
    if not receive_on():
        raise Refused(404, "Receiving telemetry is off. An admin turns it on in Settings → Telemetry.")
    if not getattr(state, "api_token", False):
        raise Refused(403, "Push telemetry with an API token that has the metrics:write scope.")
    scopes = set(getattr(state, "api_token_scopes", []) or [])
    if SCOPE not in scopes:
        raise Refused(403, "API token missing required scope: metrics:write")
    try:
        if content_length is not None and int(content_length) > MAX_BODY_BYTES:
            raise Refused(413, f"A push is at most {MAX_BODY_BYTES // (1024 * 1024)} MB.")
    except ValueError:
        raise Refused(400, "Content-Length is not a number.")
    return str(getattr(state, "api_token_id", "") or "?")


async def read_body(request: Any) -> bytes:
    """The push, read no further than the most a push may be: one sent in pieces
    names no length for `check` to read."""
    got = bytearray()
    async for chunk in request.stream():
        got += chunk
        if len(got) > MAX_BODY_BYTES:
            raise Refused(413, f"A push is at most {MAX_BODY_BYTES // (1024 * 1024)} MB.")
    return bytes(got)


async def forward(door: str, body: bytes, headers: Dict[str, str], token_id: str) -> Tuple[int, bytes, str]:
    """Hand `body` to the store's own receiver; (status, body, content type)."""
    import httpx
    from src import paced_http
    from src.rate_limiter import OutboundRateLimited
    from src.telemetry_sources import store_url

    if len(body) > MAX_BODY_BYTES:
        raise Refused(413, f"A push is at most {MAX_BODY_BYTES // (1024 * 1024)} MB.")
    url = store_url() + DOORS[door]
    keep = {k: v for k, v in headers.items() if k.lower() in _KEEP_HEADERS}
    try:
        async with httpx.AsyncClient(timeout=FORWARD_TIMEOUT, trust_env=False) as client:
            response = await paced_http.request("POST", url, client=client, content=body, headers=keep)
    except OutboundRateLimited as exc:
        _note(token_id, door, len(body), 429)
        raise Refused(429, f"The bundled Prometheus asked to slow down: {exc}") from exc
    except httpx.RequestError as exc:
        _note(token_id, door, len(body), 503)
        logger.warning("telemetry: the store at %s did not answer: %s", url, exc.__class__.__name__)
        raise Refused(503, "The bundled Prometheus is not answering. Start it with "
                           "`docker compose --profile telemetry up -d`.") from exc
    _note(token_id, door, len(body), response.status_code)
    return (response.status_code, response.content or b"",
            response.headers.get("content-type") or "text/plain")


def _note(token_id: str, door: str, size: int, status: int) -> None:
    with _lock:
        seen = _senders.setdefault(token_id, {"pushes": 0, "bytes": 0})
        seen.update(at=time.time(), door=door, status=status)
        seen["pushes"] += 1
        seen["bytes"] += size


def senders() -> List[Dict[str, Any]]:
    """Every token that pushed since the last restart, newest first, with the
    token's name where it still exists."""
    with _lock:
        seen = {k: dict(v) for k, v in _senders.items()}
    names: Dict[str, str] = {}
    try:
        from core.database import ApiToken, SessionLocal
        db = SessionLocal()
        try:
            for t in db.query(ApiToken).filter(ApiToken.id.in_(list(seen))).all():
                names[t.id] = t.name
        finally:
            db.close()
    except Exception:  # noqa: BLE001 — a name we cannot read shows as its id
        logger.debug("token names unreadable", exc_info=True)
    out = [dict(v, token_id=k, name=names.get(k)) for k, v in seen.items()]
    out.sort(key=lambda s: -s["at"])
    return out


async def status() -> Dict[str, Any]:
    """What the Receive card shows: on or off, whether the store answers and
    what it keeps, and who has pushed."""
    from src import telemetry_sources as T
    import asyncio
    on = await asyncio.to_thread(T.receive_on)
    out: Dict[str, Any] = {"on": on, "store": T.store_url(), "answering": None,
                           "retention": None, "senders": await asyncio.to_thread(senders)}
    if not on:
        return out
    source = T.bundled_source()
    try:
        info = await T.ask(source, "buildinfo")
        out["answering"] = f"Prometheus {info.get('version')}" if isinstance(info, dict) else "yes"
        flags = await T.ask(source, "flags")
        if isinstance(flags, dict):
            out["retention"] = {"time": flags.get("storage.tsdb.retention.time"),
                                "size": flags.get("storage.tsdb.retention.size")}
    except T.TelemetryError as exc:
        out["problem"] = ("The bundled Prometheus is not answering. Start it with "
                          "`docker compose --profile telemetry up -d`." if "could not be reached" in str(exc)
                          or "did not answer" in str(exc) or "resolve" in str(exc) else str(exc))
    return out
