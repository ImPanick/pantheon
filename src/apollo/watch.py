# SPDX-License-Identifier: AGPL-3.0-or-later
"""What an Apollo goal's run is doing right now, read from its own events,
and the watch that cuts it when its model stops.

The owner's test on Cybertooth (2026-12-04): GLM 4.6v Flash wrote 170 tokens
and nothing after, for as long as he left it; qwen3.8-27b spent about two and
a half minutes reading its prompt. The goal's board said "Thinking…" through
both, and the run's own time limit is lifted on a local machine
(`agent_stream_timeout_seconds`, `_cyber_unlimited`), so a model that stopped
would have held the goal for a day.

The phase here is the live SITREP: what the run is doing, for how long, and
how much, taken from the events the run streams anyway. Nothing asks a model
how it is getting on.

  - ``starting``: the run is getting ready (tools, the prompt).
  - ``reading``: the prompt went to the model and nothing has come back yet.
    A local model is reading it (prompt processing); how long that takes is
    the prompt's size against the machine.
  - ``writing``: the model is answering, or thinking out loud.
  - ``tool``: a tool the model called is running.
  - ``between``: the tools are done and the next request is being built.

Only ``reading`` and ``writing`` are the model's time, so only those two can
stall. A tool that runs long, a card that waits for the person, and the run's
own preparation are never counted against the model.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from typing import Any, Callable, Dict, Optional

logger = logging.getLogger(__name__)

# How long the model may take to send its first token of a step: reading the
# prompt. Generous, because a large prompt on a local GPU with other models
# loaded can take minutes; the owner's slowest read was about two and a half.
FIRST_WORD_SECONDS = 900.0
# How long the model may go quiet once it has started writing.
QUIET_SECONDS = 180.0


READ_SLOW = ("A local model reads a long prompt slowly, and slower still when other loaded "
             "models share its memory. Unload the models you aren't using, or pick a smaller "
             "one, then run it again.")
STOPPED_PARTWAY = ("A model that stops partway has usually run out of memory or context. Unload "
                   "the models you aren't using, or load it with a larger context, then run it "
                   "again.")


class ModelStalled(Exception):
    """The goal's model stopped: it never started answering, or it stopped
    partway. Its message is the sentence the goal shows."""


def _at(phase: Dict[str, Any], key: str, default: float) -> float:
    value = phase.get(key)
    return default if value is None else float(value)


def _minutes(seconds: float) -> str:
    seconds = max(0, int(round(seconds)))
    if seconds < 90:
        return f"{seconds} s"
    return f"{round(seconds / 60)} min"


def _tokens(n: int) -> str:
    n = max(0, int(n or 0))
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


class RunWatch:
    """The phase of one run, kept on its slot (``slot["phase"]``), and the
    deadline its model is held to."""

    def __init__(self, slot: Dict[str, Any], model: str, *,
                 clock: Callable[[], float] = time.monotonic):
        self.slot = slot
        self.model = str(model or "The model")
        self.clock = clock
        self.open_tools = 0
        self.stalled: Optional[str] = None
        self._set("starting")

    # ── what the run did ──────────────────────────────────────────────────
    def _set(self, kind: str, **more) -> None:
        now = self.clock()
        phase = {"kind": kind, "since": now, "last": now,
                 "prompt_tokens": int((self.slot.get("phase") or {}).get("prompt_tokens") or 0),
                 "tokens": 0, "round": int((self.slot.get("phase") or {}).get("round") or 0)}
        phase.update(more)
        self.slot["phase"] = phase

    def sent(self, round_num: int, prompt_tokens: int) -> None:
        """A request went to the model (`stream_agent_loop`'s ``on_model_call``)."""
        self.open_tools = 0
        self._set("reading", round=int(round_num or 0), prompt_tokens=max(0, int(prompt_tokens or 0)))

    def saw(self, data: Dict[str, Any]) -> None:
        """One event of the run's stream."""
        phase = self.slot.get("phase") or {}
        kind = data.get("type")
        if "delta" in data and not data.get("link"):
            n = max(1, len(str(data.get("delta") or "")) // 4)
            if phase.get("kind") != "writing":
                read_for = self.clock() - _at(phase, "since", self.clock())
                self._set("writing", read_seconds=round(read_for, 1) if phase.get("kind") == "reading" else None)
                phase = self.slot["phase"]
            phase["tokens"] = int(phase.get("tokens") or 0) + n
            phase["thinking"] = bool(data.get("thinking"))
            phase["last"] = self.clock()
        elif kind == "tool_start":
            self.open_tools += 1
            self._set("tool", tool=str(data.get("tool") or "a tool"))
        elif kind in ("tool_output", "tool_blocked"):
            self.open_tools = max(0, self.open_tools - 1)
            if not self.open_tools:
                self._set("between")
        elif kind == "plan_update" and phase.get("kind") == "writing":
            phase["last"] = self.clock()

    # ── the deadline ──────────────────────────────────────────────────────
    def overdue(self) -> Optional[str]:
        """The sentence the goal shows when the model stopped, else ``None``."""
        phase = self.slot.get("phase") or {}
        now = self.clock()
        if phase.get("kind") == "reading":
            waited = now - _at(phase, "since", now)
            if waited >= FIRST_WORD_SECONDS:
                about = (f" a prompt of about {_tokens(phase.get('prompt_tokens'))} tokens"
                         if phase.get("prompt_tokens") else " its prompt")
                return (f"{self.model} never started answering: it spent {_minutes(waited)} "
                        f"reading{about} and sent nothing back. {READ_SLOW}")
        elif phase.get("kind") == "writing":
            quiet = now - _at(phase, "last", now)
            if quiet >= QUIET_SECONDS:
                return (f"{self.model} stopped writing: nothing new for {_minutes(quiet)}, "
                        f"after {_tokens(phase.get('tokens'))} tokens. {STOPPED_PARTWAY}")
        return None

    async def guard(self, run: "asyncio.Task") -> None:
        """Watch until cancelled. When the model is overdue, note why and
        cancel `run`, the task the stream is read in; the run turns that into
        `ModelStalled` (`cut`)."""
        tick = max(0.01, min(1.0, FIRST_WORD_SECONDS / 4, QUIET_SECONDS / 4))
        while True:
            await asyncio.sleep(tick)
            why = self.overdue()
            if why:
                self.stalled = why
                logger.warning("Apollo run cut: %s", why)
                run.cancel()
                return

    def cut(self) -> bool:
        """After the run's task was cancelled: True when this watch did it,
        and the cancel is taken back so the run can end in its own words."""
        if not self.stalled:
            return False
        task = asyncio.current_task()
        if task is not None and hasattr(task, "uncancel"):
            task.uncancel()
        return True


def live(slot: Dict[str, Any], *, clock: Callable[[], float] = time.monotonic) -> Optional[Dict[str, Any]]:
    """The run's phase for the board: its kind, how long it has been in it,
    and the sizes that go with it. ``None`` for a run with no phase."""
    phase = slot.get("phase") if slot else None
    if not phase:
        return None
    now = clock()
    out = {"kind": phase.get("kind"),
           "seconds": max(0, int(now - _at(phase, "since", now))),
           "prompt_tokens": int(phase.get("prompt_tokens") or 0),
           "tokens": int(phase.get("tokens") or 0),
           "round": int(phase.get("round") or 0)}
    if phase.get("kind") == "writing":
        out["quiet_seconds"] = max(0, int(now - _at(phase, "last", now)))
        out["thinking"] = bool(phase.get("thinking"))
        if phase.get("read_seconds") is not None:
            out["read_seconds"] = phase["read_seconds"]
    if phase.get("tool"):
        out["tool"] = phase["tool"]
    return out


@contextlib.asynccontextmanager
async def watching(watch: Optional[RunWatch], session_id: Optional[str] = None):
    """Run the guard beside the block, and stop it after. While it runs, the
    lead's session takes the person's words (its task chat, Apollo's `tell`),
    which the loop drains at its next step (`agent_runs.steerable_while`).
    A run without a guard is still a run at work (`agent_runs.is_running`)."""
    from src import agent_runs
    if watch is None:
        with agent_runs.running_while(session_id):
            yield
        return
    guard = asyncio.get_running_loop().create_task(watch.guard(asyncio.current_task()))
    try:
        with agent_runs.steerable_while(session_id):
            yield
    finally:
        guard.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await guard
