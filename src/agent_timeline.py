# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo progress snapshots in the same retained event stream as the receipt.

Never store model output or arguments here. Export only fixed stages, timestamps
and counters. A dispatcher's record is evidence about the dispatcher, never
proof that an external effect took place.
"""
import asyncio
import json
import time

from src import events
from src.agent_stops import GENERATION_STOPS
from src.agent_runs import STEER_HOLDS

_KIND = "apollo_progress"
_LIMIT = 128
_FINISH = {"stop", "length", "tool_calls", "function_call", "content_filter", "other"}
_FIELDS = ("message_bytes", "schema_bytes", "message_count", "wire_tools", "provider_frames",
           "native_parts", "round", "attempt", "candidate", "tools_offered", "visible_chars", "thinking_chars", "native_calls", "parsed_actions",
           "start_rows", "output_rows", "blocked_rows", "steers_picked_up", "missed_checkpoints")
_STAGES = {"started", "model_request", "provider_payload", "first_output", "streaming", "parsed",
           *STEER_HOLDS.values(), "failed", "stopped", "stream_ended", *GENERATION_STOPS}


class Timeline:
    def __init__(self, sid, owner):
        self.sid, self.owner = sid, owner
        self.run_id = events.current_run_id()
        self.started = time.monotonic()
        self.last = self.started
        self.first = True
        self.counts = dict.fromkeys(_FIELDS, 0)
        self.end = None
        self.keep_empty_stop = False

    async def save(self, stage):
        self.last = time.monotonic()
        try:
            ok = await asyncio.to_thread(
                events.record_event, _KIND, name=stage, session_id=self.sid, owner=self.owner,
                duration_ms=int((self.last - self.started) * 1000), detail=self.counts.copy())
        except Exception:
            ok = False
        if not ok:
            self.counts["missed_checkpoints"] += 1

    def _reset_payload(self):
        for key in ("message_count", "wire_tools", "message_bytes", "schema_bytes", "finish"):
            self.counts.pop(key, None)
        self.counts.update(provider_frames=0, native_parts=0)

    async def request(self, number, index, offered):
        # A prepared request, including each fallback candidate. The first
        # received output is recorded independently.
        self._reset_payload()
        self.counts["attempt"] += 1
        self.counts.update(round=number, candidate=index + 1, tools_offered=offered)
        self.first = True
        await self.save("model_request")

    async def payload(self, body):
        """Record shape only. An absent provider marker is never inferred."""
        def measure():
            def size(items):
                return len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode()) if items else 0
            messages = body.get("messages") or []
            tools = body.get("tools") or []
            return dict(message_count=len(messages), wire_tools=len(tools),
                        message_bytes=size(messages), schema_bytes=size(tools))

        self._reset_payload()
        try:
            self.counts.update(await asyncio.to_thread(measure))
        except (TypeError, ValueError, OverflowError, RecursionError):
            self.counts["missed_checkpoints"] += 1
        await self.save("provider_payload")

    def provider_finish(self, value):
        self.counts["finish"] = value if isinstance(value, str) and value in _FINISH else "other"

    async def parsed(self, native, blocks):
        self.counts["native_calls"] += native
        self.counts["parsed_actions"] += blocks
        if native or blocks:
            await self.save("parsed")

    async def observe(self, data):
        if not isinstance(data, dict):
            return
        kind = data.get("type")
        if isinstance(data.get("delta"), str) and data["delta"]:
            self.counts["thinking_chars" if data.get("thinking") else "visible_chars"] += len(data["delta"])
            if self.first:
                self.first = False
                await self.save("first_output")
            elif time.monotonic() - self.last >= 30:
                await self.save("streaming")
        elif kind == "tool_start":
            self.counts["start_rows"] += 1
        elif kind == "tool_output":
            self.counts["output_rows"] += 1
        elif kind == "tool_blocked":
            self.counts["blocked_rows"] += 1
        elif kind == "steer_applied":
            self.counts["steers_picked_up"] += len(data.get("steers") or ())
        elif kind in STEER_HOLDS:
            self.end = STEER_HOLDS[kind]
        elif kind == "agent_terminal":
            code = ((data.get("data") or {}).get("failure") or {}).get("code")
            self.end = code if isinstance(code, str) and code in GENERATION_STOPS else "failed"

    async def finish(self, status):
        stage = "stopped" if status == "stopped" else self.end or (
            "failed" if status == "error" else "stream_ended")
        await self.save(stage)


def export_turn(db, sid, owner, run_id):
    """Only this receipt. An absent binding never means the most recent turn."""
    from core.database import Event

    rows = db.query(Event.id, Event.ts, Event.name, Event.duration_ms, Event.detail).filter(
        Event.owner == owner, Event.session_id == sid, Event.kind == _KIND,
        Event.run_id == run_id).order_by(Event.id.desc()).limit(_LIMIT + 1).all()
    recent = [r for r in reversed(rows[:_LIMIT]) if r.name in _STAGES]
    if not recent:
        return None
    selected = []
    for r in recent:
        try:
            raw = json.loads(r.detail or "{}")
        except (TypeError, ValueError, RecursionError):
            raw = {}
        counts = {k: raw[k] for k in _FIELDS if isinstance(raw, dict)
                  and type(raw.get(k)) is int and 0 <= raw[k] < 2**63}
        if isinstance(raw, dict) and isinstance(raw.get("finish"), str) and raw["finish"] in _FINISH:
            counts["finish"] = raw["finish"]
        elapsed = r.duration_ms if type(r.duration_ms) is int and r.duration_ms >= 0 else None
        selected.append((r.id, {"at_utc": r.ts.isoformat() + "Z",
                                "stage": r.name, "elapsed_ms": elapsed, **counts}))
    # A rendered tool_start precedes permission checks. Only real dispatcher
    # records have an outcome here. Never load their detail or tool name.
    calls = db.query(Event.id, Event.ts, Event.outcome).filter(
        Event.owner == owner, Event.session_id == sid, Event.kind == "tool_call",
        Event.run_id == run_id).order_by(Event.id.desc()).limit(_LIMIT + 1).all()
    for r in calls[:_LIMIT]:
        outcome = r.outcome if r.outcome in {"ok", "error", "blocked", "exception", "cancelled"} else "unknown"
        selected.append((r.id, {"at_utc": r.ts.isoformat() + "Z",
                                "stage": "dispatcher_record", "outcome": outcome}))
    return {"schema": "apollo.progress.v1", "receipt_prefix": run_id[:8],
            "earlier_rows_omitted": len(rows) > _LIMIT or len(calls) > _LIMIT,
            "timeline": [row for _, row in sorted(selected)]}
