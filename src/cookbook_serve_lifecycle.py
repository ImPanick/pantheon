# SPDX-License-Identifier: AGPL-3.0-or-later
"""Forge serve lifecycle: kills scheduler-owned serves whose end-of-
window has passed.

Pairs with action_cookbook_serve in builtin_actions.py — that action
stamps the task it launches with `_scheduledStopAtMs`, this loop ticks
every 60s and kills any serve whose stamp is in the past.

Single small module. Delete this file + the registration line in app.py
and the feature stops doing anything; scheduler-launched serves just
stay up until the user kills them manually.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from pathlib import Path

import httpx
from core.constants import internal_api_base
from src.constants import COOKBOOK_STATE_FILE
from src import paced_http  # `B1014`: NO_PROXY ranges, read for every client

logger = logging.getLogger(__name__)


def _internal_headers() -> dict:
    """The token and no person: this loop acts for nobody, so `require_admin`
    and the shell's gate answer it as Pantheon itself (`B1175`). Not
    `src.tools._common._internal_headers`, which names the person a tool call
    acts for (`B1179`) — the stop at window-end must not depend on whose
    context happened to be bound."""
    from core.middleware import INTERNAL_TOOL_HEADER, INTERNAL_TOOL_TOKEN
    return {INTERNAL_TOOL_HEADER: INTERNAL_TOOL_TOKEN}


async def _delete_endpoint_for_task(task: dict) -> None:
    """Drop the auto-registered model endpoint for a scheduled-stop serve.

    Without this, killing the tmux session leaves the endpoint sitting in
    the picker (probe goes offline; chats still try to route there) and
    the user has to delete it by hand in Settings -> Endpoints.

    `B1928`: the DELETE names the serve that was stopped, and the route
    removes the row only while that serve still owns it. A later serve at
    the same URL reuses the row under the same id, and the old task's stop
    used to delete it from under the running serve. (The host/port it also
    worked out here was never read, and is gone.)
    """
    endpoint_id = str(task.get("_endpointId") or task.get("endpointId") or "").strip()
    serve_session_id = str(task.get("sessionId") or task.get("id") or "").strip()
    if not endpoint_id:
        logger.info(
            "cookbook_serve_lifecycle: task %s has no endpoint id; skipping endpoint deletion",
            serve_session_id,
        )
        return
    if not serve_session_id:
        logger.info(
            "cookbook_serve_lifecycle: the task of endpoint %s names no serve; keeping it",
            endpoint_id,
        )
        return
    try:
        async with httpx.AsyncClient(
                timeout=8, mounts=paced_http.direct_mounts(internal_api_base())) as client:
            r = await client.get(
                f"{internal_api_base()}/api/model-endpoints",
                headers=_internal_headers(),
            )
            if r.status_code >= 400:
                return
            eps = r.json() if r.content else []
            # Delete only the endpoint created by this scheduled serve. URL
            # matching is unsafe because a later scheduled serve can reuse the
            # same host:port after an older task has gone stale.
            ep = next((e for e in eps if e.get("id") == endpoint_id), None)
            if ep:
                resp = await client.delete(
                    f"{internal_api_base()}/api/model-endpoints/{ep['id']}",
                    params={"expected_cookbook_serve_session_id": serve_session_id},
                    headers=_internal_headers(),
                )
                if resp.status_code in (404, 409):
                    logger.info(
                        f"cookbook_serve_lifecycle: kept endpoint {ep.get('id')} "
                        f"({ep.get('base_url')}): it is gone or a newer serve owns it "
                        f"(HTTP {resp.status_code})"
                    )
                elif resp.status_code >= 400:
                    logger.warning(
                        f"cookbook_serve_lifecycle: endpoint {ep.get('id')} delete "
                        f"answered HTTP {resp.status_code}"
                    )
                else:
                    logger.info(
                        f"cookbook_serve_lifecycle: deleted endpoint {ep.get('id')} "
                        f"({ep.get('base_url')}) after scheduled stop"
                    )
    except Exception as e:
        logger.warning(f"cookbook_serve_lifecycle: endpoint delete failed: {e}")


async def _stop_serve(session_id: str, remote_host: str = "", ssh_port: str = "") -> bool:
    """Kill the tmux session that hosts the serve.

    There's no `/api/model/stop` route — the cookbook UI and the chat
    agent both kill via `/api/shell/exec` running a `tmux kill-session`
    (wrapped in ssh for remote hosts). Mirror that here so the
    lifecycle loop can actually stop scheduler-launched serves at
    window-end. Without this, the action stamped `_scheduledStopAtMs`
    correctly but every kill attempt failed silently (the route
    returned 404 and the result was logged as "failed").
    """
    import shlex
    if remote_host:
        port_flag = f"-p {shlex.quote(str(ssh_port))} " if ssh_port and str(ssh_port) != "22" else ""
        cmd = (
            f"ssh -o ConnectTimeout=5 -o StrictHostKeyChecking=no "
            f"{port_flag}{shlex.quote(remote_host)} "
            f"'tmux kill-session -t {shlex.quote(session_id)}'"
        )
    else:
        cmd = f"tmux kill-session -t {shlex.quote(session_id)}"
    try:
        async with httpx.AsyncClient(
                timeout=15, mounts=paced_http.direct_mounts(internal_api_base())) as client:
            r = await client.post(
                f"{internal_api_base()}/api/shell/exec",
                json={"command": cmd},
                headers=_internal_headers(),
            )
            if r.status_code >= 400:
                return False
            data = r.json() if r.content else {}
            ec = data.get("exit_code")
            # tmux returns non-zero when the session is already gone
            # ("can't find session: ..."). That's still "stop succeeded"
            # from our POV — the goal is no live session at the end.
            if ec in (None, 0):
                return True
            stderr = (data.get("stderr") or "").lower()
            return "no server" in stderr or "can't find session" in stderr or "session not found" in stderr
    except Exception as e:
        logger.warning(f"cookbook_serve_lifecycle: stop {session_id} failed: {e}")
        return False


async def _tick() -> None:
    state_path = Path(COOKBOOK_STATE_FILE)
    if not state_path.exists():
        return
    try:
        state = json.loads(state_path.read_text(encoding="utf-8"))
    except Exception as e:
        logger.warning("cookbook_serve_lifecycle: state file unreadable (%s), skipping tick", e)
        return
    tasks = state.get("tasks") or []
    now_ms = int(time.time() * 1000)
    to_stop = []
    for t in tasks:
        if not isinstance(t, dict):
            continue
        stop_at = t.get("_scheduledStopAtMs")
        if not isinstance(stop_at, (int, float)):
            continue
        if stop_at > now_ms:
            continue
        if (t.get("status") or "").lower() in {"stopped", "ended", "killed", "crashed"}:
            continue
        sid = t.get("sessionId") or t.get("id")
        if not sid:
            continue
        to_stop.append((sid, t.get("remoteHost") or "", t.get("sshPort") or ""))
    if not to_stop:
        return
    # Re-read state once before writing so we capture any updates from
    # concurrent UI syncs.
    stopped_any = False
    successfully_stopped_sids = set()
    for sid, host, port in to_stop:
        ok = await _stop_serve(sid, host, port)
        logger.info(f"cookbook_serve_lifecycle: stop {sid} (host={host or 'local'}): {'ok' if ok else 'failed'}")
        if ok:
            stopped_any = True
            successfully_stopped_sids.add(sid)
            # Drop the auto-registered endpoint so the model picker and
            # the chat router don't keep pointing at a dead server.
            for t in tasks:
                if isinstance(t, dict) and (t.get("sessionId") == sid or t.get("id") == sid):
                    if t.get("type") == "serve":
                        await _delete_endpoint_for_task(t)
                    t["status"] = "stopped"
                    t["_scheduledStopAtMs"] = None
                    t["_lastStatusFlipAt"] = now_ms
                    break
    if stopped_any:
        try:
            from core.atomic_io import atomic_write_json
            from core.shared_store import holding
            # Re-read the state file so concurrent UI writes (task adds,
            # status flips, config edits) are not silently overwritten.
            # Apply only our stop mutations to the fresh snapshot.
            with holding(state_path):
                try:
                    fresh = json.loads(state_path.read_text(encoding="utf-8"))
                    fresh_tasks = fresh.get("tasks") or []
                except Exception:
                    fresh = state
                    fresh_tasks = tasks
                for ft in fresh_tasks:
                    if not isinstance(ft, dict):
                        continue
                    ft_sid = ft.get("sessionId") or ft.get("id")
                    if ft_sid in successfully_stopped_sids:
                        ft["status"] = "stopped"
                        ft["_scheduledStopAtMs"] = None
                        ft["_lastStatusFlipAt"] = now_ms
                fresh["tasks"] = fresh_tasks
                atomic_write_json(state_path, fresh)
        except Exception as e:
            logger.warning(f"cookbook_serve_lifecycle: state write failed: {e}")


async def cookbook_serve_lifecycle_loop() -> None:
    """Forever-loop. Registered as a startup task in app.py."""
    from src.jitter import sleep_jittered
    await sleep_jittered(20)  # let the rest of startup settle
    while True:
        try:
            await _tick()
        except Exception as e:
            logger.warning(f"cookbook_serve_lifecycle tick failed: {e}")
        await sleep_jittered(60)
