# SPDX-License-Identifier: AGPL-3.0-or-later
"""A step cut off mid-run is said to be maybe-done (`B2500`).

When Pantheon stops while an agent's tool is running (a crash, a power cut, a
container restart), the turn's reply is never saved, and the step that was
running may have happened in full, in part, or not at all. Nothing said so: the
chat simply ended at the person's message, and the next turn started as if the
step had never been asked for. A file half-written or a mail that went out was
news to both the person and the model.

So, before a tool that changes something runs, one row says it is about to
(`tool_intent`), and when it ends, however it ends, one row says so
(`tool_settled`). Both go in the append-only events table every other tool row
already goes in (`Law 14`), and both hold only the tool's name, the chat, the
owner and the time: **no arguments and no output**, because the table outlives
the chat by design and a step's content is the chat's.

When Pantheon starts again, `sweep_interrupted` looks for intents a previous
process opened and never settled. Each one becomes a `tool_interrupted` row,
under the run it belonged to so the run's receipt shows it, and each chat that
had one gets one message from the server in its thread, naming the steps and
saying they may or may not have finished.

What counts as a change is `tool_capabilities`' answer, the same one the
approval gate reads: a tool that writes, runs code, acts outside Pantheon,
changes settings or destroys counts, and so does any tool that module does not
know, because an unknown tool fails high there too. Reads write no rows.

With more than one copy of Pantheon on one database, a step another copy opened
is a step that copy may be running: an intent names its copy, and only the
steps of a copy that has stopped (`leader.copy_is_gone`) are read as cut off.
The copy holding the duties lease looks for them all the while (`sweep_loop`),
because a copy can stop with no other starting.

Retention is the events table's (`events_retention_days`), and the sweep looks
back no further than `SWEEP_DAYS`: a step older than that has been news for a
week already.
"""
from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

INTENT_KIND = "tool_intent"
SETTLED_KIND = "tool_settled"
INTERRUPTED_KIND = "tool_interrupted"

#: How far back a start-up looks for a step left open.
SWEEP_DAYS = 7
#: The most open steps one start-up turns into notes. A store with more than
#: this many is not a store a list in a chat helps.
SWEEP_LIMIT = 500

#: This process. An intent carries it, so a sweep never closes a step that a
#: tool in this same process has open right now.
BOOT_ID = uuid.uuid4().hex

#: With more than one copy: how often the leader looks for steps a stopped copy
#: left, and how old a step must be that names no copy (one an older Pantheon
#: opened, perhaps still running beside this one during an update).
SWEEP_EVERY = 60.0
NAMELESS_AFTER = timedelta(hours=1)

#: The metadata key the server's message carries, so a reader can tell it from
#: a model's reply.
NOTE_KEY = "interrupted_steps"


def _changing_effects():
    from src.tool_capabilities import ToolEffect
    return frozenset({
        ToolEffect.WRITE_WORKSPACE, ToolEffect.WRITE_PRIVATE, ToolEffect.EXECUTE_CODE,
        ToolEffect.EXTERNAL_SIDE_EFFECT, ToolEffect.ADMIN_CHANGE, ToolEffect.DESTRUCTIVE,
    })


def changes_something(tool_name: Any) -> bool:
    """Whether a tool may change something outside the run. Unknown: yes."""
    try:
        from src.tool_capabilities import capabilities_for_tool
        caps = capabilities_for_tool(tool_name)
    except Exception:
        return True
    if not caps.known:
        return True
    return bool(caps.effects & _changing_effects())


def begin(tool_name: Any, *, session_id: Optional[str], owner: Optional[str]) -> Optional[str]:
    """Write that a changing step is about to run, and return its id.

    None for a step that changes nothing, or when the row could not be written:
    a ledger that cannot write must never stop the tool.
    """
    if not changes_something(tool_name):
        return None
    intent = uuid.uuid4().hex
    try:
        from src.events import record_event
        ok = record_event(INTENT_KIND, name=str(tool_name or "?"), session_id=session_id,
                          owner=owner, outcome="open",
                          detail={"intent": intent, "boot": BOOT_ID, **_this_copy()})
    except Exception:
        ok = False
    return intent if ok else None


def settle(intent: Optional[str], tool_name: Any, *, session_id: Optional[str],
           owner: Optional[str], outcome: str = "ok") -> None:
    """Write that the step `begin` opened has ended. Never raises."""
    if not intent:
        return
    try:
        from src.events import record_event
        record_event(SETTLED_KIND, name=str(tool_name or "?"), session_id=session_id,
                     owner=owner, outcome=outcome or "ok", detail={"intent": intent})
    except Exception:
        # `record_event` never raises; this guards only its import. An unsettled
        # intent is the safe side: the next start says the step may not have run.
        pass


def _this_copy() -> Dict[str, str]:
    from src import leader
    return {} if leader.alone() else {"copy": leader.REPLICA_ID}


def _still_running_elsewhere(row, detail: Dict[str, Any], now) -> bool:
    """Whether the copy that opened this step may be running it right now."""
    from src import leader
    if leader.alone():
        return False
    copy = detail.get("copy")
    if not copy:
        return row.ts is not None and row.ts > now - NAMELESS_AFTER
    return copy != leader.REPLICA_ID and not leader.copy_is_gone(copy)


def _detail(row) -> Dict[str, Any]:
    try:
        value = json.loads(row.detail) if row.detail else {}
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def open_steps(db, *, days: int = SWEEP_DAYS, now=None) -> List[Dict[str, Any]]:
    """Every step a previous process opened in the last `days` and nobody closed."""
    from core.database import Event
    from src.utc_clock import utcnow_naive
    now = now or utcnow_naive()
    since = now - timedelta(days=days)
    rows = (db.query(Event)
            .filter(Event.kind.in_((INTENT_KIND, SETTLED_KIND, INTERRUPTED_KIND)), Event.ts >= since)
            .order_by(Event.ts.asc(), Event.id.asc()).all())
    closed = set()
    opened: Dict[str, Any] = {}
    for row in rows:
        d = _detail(row)
        intent = d.get("intent")
        if not isinstance(intent, str) or not intent:
            continue
        if row.kind == INTENT_KIND:
            if d.get("boot") != BOOT_ID:
                opened[intent] = row
        else:
            closed.add(intent)
    out = []
    for intent, row in opened.items():
        if intent in closed or _still_running_elsewhere(row, _detail(row), now):
            continue
        out.append({"intent": intent, "tool": row.name or "?", "session_id": row.session_id,
                    "owner": row.owner, "run_id": row.run_id, "started": row.ts})
    return out[:SWEEP_LIMIT]


def _when(ts) -> str:
    try:
        return ts.strftime("%Y-%m-%d %H:%M UTC")
    except Exception:
        return "an unknown time"


def note_text(steps: List[Dict[str, Any]]) -> str:
    """What the chat is told, in words a person and a model both read."""
    names = []
    for s in steps:
        names.append(f"`{s['tool']}` (started {_when(s.get('started'))})")
    if len(names) == 1:
        head = f"Pantheon stopped while a step was still running: {names[0]}."
    else:
        head = "Pantheon stopped while these steps were still running: " + ", ".join(names) + "."
    return (head + " It may have finished, partly finished, or not run at all, "
            "so check what it was changing before relying on it.")


def sweep_interrupted(session_manager=None, *, now=None) -> Dict[str, Any]:
    """Close every step a previous process left open, and tell each chat.

    Run once at start-up, before any turn. Returns what it did. Never raises.
    """
    done: Dict[str, Any] = {"closed": 0, "chats_told": 0}
    try:
        from core.database import SessionLocal, Event
        db = SessionLocal()
        try:
            steps = open_steps(db, now=now)
            for s in steps:
                db.add(Event(kind=INTERRUPTED_KIND, name=s["tool"], session_id=s["session_id"],
                             run_id=s["run_id"], owner=s["owner"], outcome="interrupted",
                             detail=json.dumps({"intent": s["intent"],
                                                "started": s["started"].isoformat() if s.get("started") else None},
                                               sort_keys=True)))
            db.commit()
        finally:
            db.close()
    except Exception as e:
        logger.warning("Could not look for steps a stop cut off: %s: %s", type(e).__name__, e)
        return done
    done["closed"] = len(steps)
    by_chat: Dict[str, List[Dict[str, Any]]] = {}
    for s in steps:
        if s.get("session_id"):
            by_chat.setdefault(s["session_id"], []).append(s)
    if not by_chat:
        return done
    if session_manager is None:
        try:
            from src.ai_interaction import get_session_manager
            session_manager = get_session_manager()
        except Exception:
            session_manager = None
    if session_manager is None:
        return done
    from core.models import ChatMessage
    for chat_id, chat_steps in by_chat.items():
        try:
            if session_manager.get_session(chat_id) is None:
                continue
            session_manager.add_message(chat_id, ChatMessage(
                "assistant", note_text(chat_steps),
                metadata={NOTE_KEY: [{"tool": s["tool"],
                                      "started": s["started"].isoformat() if s.get("started") else None}
                                     for s in chat_steps]},
            ))
            done["chats_told"] += 1
        except Exception as e:
            # A chat deleted since, or one in a compartment that is locked:
            # the rows above still say what happened.
            logger.info("Could not tell chat %s about a cut-off step: %s", chat_id, type(e).__name__)
    try:
        session_manager.save_sessions()
    except Exception as e:
        # The notes are in memory and saved with the next save; the rows above
        # are the record either way.
        logger.info("Could not save the chats told about cut-off steps: %s", type(e).__name__)
    if done["closed"]:
        logger.info("Closed %d step(s) a stop cut off; told %d chat(s)", done["closed"], done["chats_told"])
    return done


async def sweep_loop() -> None:
    """With more than one copy: the leader's look for steps a stopped copy left."""
    import asyncio
    from src.jitter import sleep_jittered
    while True:
        await asyncio.to_thread(sweep_interrupted)
        await sleep_jittered(SWEEP_EVERY)


__all__ = [
    "INTENT_KIND", "SETTLED_KIND", "INTERRUPTED_KIND", "NOTE_KEY", "SWEEP_DAYS", "BOOT_ID",
    "changes_something", "begin", "settle", "open_steps", "note_text", "sweep_interrupted", "sweep_loop",
]
