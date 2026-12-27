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

from typing import Any, Dict, Optional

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

    def _audit_grants(request: Request, before: Optional[Dict[str, Any]], after: Dict[str, Any]) -> None:
        """`B2676`. A change to which groups may read a source is an access
        audit row, granted and revoked named."""
        from src import telemetry_sources as T
        from src.auth_helpers import get_current_user
        was = set(T.granted_groups(before or {}))
        now = set(T.granted_groups(after))
        if was == now:
            return
        from src.events import record_access_audit
        actor = get_current_user(request) or ""
        record_access_audit("telemetry_source_granted", actor=actor, subject=after.get("name"),
                            subject_id=after.get("id"),
                            detail={"granted": sorted(now - was), "revoked": sorted(was - now)})

    @router.get("/sources")
    async def list_telemetry_sources(request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        from src import telemetry_backends as B
        return {"sources": await asyncio.to_thread(T.list_sources), "kinds": list(T.KINDS), "auths": list(T.AUTHS),
                "influx_versions": list(B.INFLUX_VERSIONS)}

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
        await asyncio.to_thread(_audit_grants, request, None, saved)
        return {"source": saved}

    @router.patch("/sources/{source_id}")
    async def edit_telemetry_source(source_id: str, request: Request):
        require_admin(request)
        from src import telemetry_sources as T
        data = await _body(request)
        before = await asyncio.to_thread(T._load, source_id)
        try:
            saved = await asyncio.to_thread(T.save_source, data, source_id)
        except T.TelemetryError as exc:
            raise HTTPException(400, str(exc))
        await asyncio.to_thread(_audit_grants, request, before, saved)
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

    @router.get("/health")
    async def telemetry_health(request: Request, source: str = "", host: str = ""):
        """`B2599`, phase 5. Every host's health as data — the numbers the
        agent's `health` reads, and what is firing on each — for the Hosts
        card now and the dashboard later (the owner, 2026-12-19: *"The Agent
        can ingest the raw data, while the user can ingest visual data"*).
        A signed-in person holding `can_query_telemetry`; not a token."""
        from src.auth_helpers import get_current_user
        from src import telemetry_alerts as A
        from src import telemetry_health as H
        from src import telemetry_sources as T
        if getattr(request.state, "api_token", False):
            raise HTTPException(403, "Host health is read by a signed-in person, not a token.")
        person = get_current_user(request)
        if not await asyncio.to_thread(T.may_query, person):
            raise HTTPException(403, "This account may not read telemetry. An admin allows it in "
                                     "Settings → Users (“Read telemetry”).")
        sources = await asyncio.to_thread(T.list_sources, include_disabled=False, reader=person or "")
        try:
            if source:
                chosen = await asyncio.to_thread(T.pick_source, source, person or "")
            elif sources:
                # The card opens on the first source (the received store when
                # Receive is on) rather than asking which.
                chosen = await asyncio.to_thread(T._load, sources[0]["id"])
            else:
                raise T.TelemetryError("No telemetry source is linked. Link one below, or turn "
                                       "on Receive.")
        except T.TelemetryError as exc:
            raise HTTPException(400, str(exc))
        if chosen.get("kind") not in T.PROMQL_KINDS:
            # `B2629`: an InfluxDB, Graphite or Zabbix source has no host
            # model here; the card shows what the agent reads.
            from src import telemetry_backends as B
            try:
                summary = await B.health(chosen, host or None)
            except T.TelemetryError as exc:
                summary = str(exc)
            return {"source": {"id": chosen["id"], "name": chosen["name"]},
                    "sources": [{"id": s["id"], "name": s["name"]} for s in sources],
                    "hosts": [], "devices": [], "failed": 0, "thresholds": H.THRESHOLDS,
                    "summary": summary}
        from src import telemetry_kinds as K
        (hosts, failed), (devices, dfailed) = await asyncio.gather(
            H.health(chosen, host or None), K.devices(chosen, name=host or None))
        firing = (await asyncio.to_thread(A.status))["firing"]
        by_host = {}
        for alert in firing:
            by_host.setdefault(alert.get("instance") or "", []).append(alert)
        return {"source": {"id": chosen["id"], "name": chosen["name"]},
                "sources": [{"id": s["id"], "name": s["name"]} for s in sources],
                "hosts": [dict(h.as_dict(), alerts=by_host.get(h.instance, [])) for h in hosts],
                # `B2620`: switches, UPSes, BMCs, Proxmox, probes and the rest,
                # with the line the model reads.
                "devices": [dict(d.as_dict(), line=K.line_for(d), alerts=by_host.get(d.name, []))
                            for d in devices],
                "failed": failed + dfailed, "thresholds": H.THRESHOLDS}

    # `B2621`. Devices the bundled store polls: switches, UPSes, BMCs,
    # Proxmox, websites. Admin only; a secret goes in and never comes back.
    @router.get("/watch")
    async def list_watched_devices(request: Request):
        require_admin(request)
        from src import telemetry_targets as W
        targets = await asyncio.to_thread(W.list_targets)
        seen = await W.status() if targets else {}
        return {"targets": [dict(t, scrape=seen.get(t["name"])) for t in targets],
                "kinds": W.WATCH_TITLES, "snmp_modules": list(W.SNMP_MODULES),
                "snmp_auth": list(W.SNMP_AUTH), "snmp_priv": list(W.SNMP_PRIV)}

    @router.post("/watch")
    async def watch_a_device(request: Request):
        require_admin(request)
        from src import telemetry_targets as W
        data = await _body(request)
        try:
            saved = await asyncio.to_thread(W.save_target, data)
        except W.TargetError as exc:
            raise HTTPException(400, str(exc))
        logger.info("telemetry: watching %r (%s)", saved["name"], saved["kind"])
        return {"target": saved, "applied": await W.apply()}

    @router.patch("/watch/{target_id}")
    async def edit_watched_device(target_id: str, request: Request):
        require_admin(request)
        from src import telemetry_targets as W
        data = await _body(request)
        try:
            saved = await asyncio.to_thread(W.save_target, data, target_id)
        except W.TargetError as exc:
            raise HTTPException(400, str(exc))
        return {"target": saved, "applied": await W.apply()}

    @router.delete("/watch/{target_id}")
    async def stop_watching_a_device(target_id: str, request: Request):
        require_admin(request)
        from src import telemetry_targets as W
        if not await asyncio.to_thread(W.delete_target, target_id):
            raise HTTPException(404, "That device is not here any more.")
        return {"removed": True, "applied": await W.apply()}

    @router.get("/receive")
    async def telemetry_receive_status(request: Request):
        """`B2597`. The Receive card: on or off, whether the bundled store
        answers and what it keeps, and which tokens have pushed."""
        require_admin(request)
        from src import telemetry_receive as R
        return await R.status()

    return router
