# SPDX-License-Identifier: AGPL-3.0-or-later
"""`DR-3`. Parallel research: how many researchers a run gets, which
sub-questions each one takes, and what paid work they may spend.

The owner's terms: parallel agents behind a switch, *"as users may not have the
hardware to run too much parallel"*. So the setting is Off, Auto or a number,
and Auto is Off wherever the research model is local: every local model call
already waits its turn at `llm_core._local_model_slot`, one at a time, so a
second researcher on the same GPU only holds more pages in memory while it
queues. On an API model Auto sizes the team to the question (Anthropic's
effort rules: one for a simple question, a few for a comparison, more for a
broad one), never past the room the install's agent limit leaves
(`agents_max_concurrent`).

Paid models are capped and local ones are not, as everywhere in Pantheon: a run
on an API-billed endpoint counts its tokens, and once they pass
`research_parallel_token_cap` it stops spawning researchers and finishes on
one. A local run counts nothing and is never stopped for spend.
"""

from __future__ import annotations

import logging
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

SETTING = "research_parallel"
CAP_SETTING = "research_parallel_token_cap"
CHOICES = ("off", "auto", "2", "3", "4", "6", "8")
MAX_WORKERS = 8
AUTO_CEILING = 4
CAP_DEFAULT = 500_000
CAP_RANGE = (0, 1_000_000_000)


def parse(raw: Any) -> Tuple[str, int]:
    """The setting as ``(mode, n)``: ``("off", 1)``, ``("auto", 0)`` or
    ``("fixed", n)`` with ``2 <= n <= MAX_WORKERS``. Anything else is Off: a
    value nobody chose never multiplies a run."""
    if isinstance(raw, bool) or raw is None:
        return ("off", 1)
    text = str(raw).strip().lower()
    if text == "auto":
        return ("auto", 0)
    try:
        n = int(text)
    except ValueError:
        return ("off", 1)
    if n <= 1:
        return ("off", 1)
    return ("fixed", min(MAX_WORKERS, n))


def check(raw: Any) -> str:
    """A value fit to store, or ``ValueError`` with the sentence to show."""
    if isinstance(raw, int) and not isinstance(raw, bool):
        raw = str(raw)
    text = str(raw or "").strip().lower()
    if text not in CHOICES:
        raise ValueError(f"{SETTING} is one of: {', '.join(CHOICES)}")
    return text


def effort(n_sub_questions: int, category: Optional[str], ceiling: int) -> int:
    """How many researchers a question earns: one for a single thread, up to
    four for a comparison (one a side and room to spare), one a sub-question
    for anything broader, never past ``ceiling``."""
    n = max(0, int(n_sub_questions or 0))
    if n <= 1:
        return 1
    if (category or "").lower() == "comparison":
        return max(1, min(ceiling, 4, n))
    return max(1, min(ceiling, n))


def free_agent_slots() -> int:
    """`agents_max_concurrent` less the agent runs going now: what parallel
    research may take without crowding the install's own agents. A failed
    read gives the limit itself, which is never below one."""
    try:
        from src.agents.runtime import agent_runs_running, max_concurrent
    except Exception:
        return 2
    limit = max_concurrent()
    try:
        from core.database import SessionLocal
        db = SessionLocal()
        try:
            busy = agent_runs_running(db)
        finally:
            db.close()
    except Exception:
        logger.debug("[research] could not count agent runs; using the limit", exc_info=True)
        return limit
    return max(0, limit - busy)


def is_local(endpoint: Optional[str]) -> bool:
    """Does this endpoint go through the local model gate? Asked the way
    `llm_core._local_model_slot` asks it, so Auto and the gate agree."""
    try:
        from src.model_context import is_local_endpoint
        return bool(is_local_endpoint(endpoint or ""))
    except Exception:
        return False


def billed(endpoint: Optional[str]) -> bool:
    """`apollo.budget.billed`: unknown is paid, the cautious side."""
    try:
        from src.apollo.budget import billed as _billed
        return bool(_billed(endpoint))
    except Exception:
        return True


def resolve(raw: Any, endpoint: Optional[str], n_sub_questions: int,
            category: Optional[str] = None, *, local: Optional[bool] = None,
            slots: Optional[int] = None) -> Tuple[int, str]:
    """``(workers, why)`` for a run: ``workers`` is 1 for a serial run.
    ``local`` and ``slots`` are asked when not given."""
    mode, n = parse(raw)
    if mode == "off":
        return (1, "off")
    if mode == "auto":
        if local is None:
            local = is_local(endpoint)
        if local:
            return (1, "local model")
        want = effort(n_sub_questions, category, AUTO_CEILING)
    else:
        want = min(n, max(1, int(n_sub_questions or 0)))
    if want <= 1:
        return (1, "one sub-question")
    if slots is None:
        slots = free_agent_slots()
    # The run itself is one of the agent slots it is counted against.
    room = max(1, int(slots))
    if want > room:
        return (room, f"agent limit leaves room for {room}")
    return (want, mode)


def split(items: List[int], n: int) -> List[List[int]]:
    """``items`` dealt round-robin into at most ``n`` non-empty slices."""
    n = max(1, min(int(n), len(items))) if items else 1
    out: List[List[int]] = [[] for _ in range(n)]
    for i, item in enumerate(items):
        out[i % n].append(item)
    return [s for s in out if s]


def token_cap(settings: Optional[Dict] = None) -> int:
    """The cap on a paid run's tokens before it stops spawning researchers;
    0 is no cap."""
    if settings is None:
        try:
            from src.settings import get_setting
            raw = get_setting(CAP_SETTING, CAP_DEFAULT)
        except Exception:
            raw = CAP_DEFAULT
    else:
        raw = settings.get(CAP_SETTING, CAP_DEFAULT)
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return CAP_DEFAULT
    return max(CAP_RANGE[0], min(CAP_RANGE[1], value))


class TokenMeter:
    """A run's model tokens, counted only on a billed endpoint. The count is
    the estimate `model_context` makes for compaction (no endpoint reports
    usage through `llm_call_async`), in and out."""

    def __init__(self, billed: bool, cap: int):
        self.billed = bool(billed)
        self.cap = max(0, int(cap or 0))
        self.used = 0

    def add(self, messages: List[Dict], response: Any) -> None:
        if not self.billed:
            return
        try:
            from src.model_context import estimate_text_tokens, estimate_tokens
            self.used += estimate_tokens(messages) + estimate_text_tokens(response or "")
        except Exception:
            logger.debug("[research] token estimate failed", exc_info=True)

    def over(self) -> bool:
        return self.billed and self.cap > 0 and self.used >= self.cap


def view(workers: List[Dict]) -> List[Dict]:
    """What the research card and Apollo's pane draw of each researcher: its
    number, the sub-questions it took (trimmed) and where it is."""
    out = []
    for w in workers or []:
        out.append({
            "n": int(w.get("n") or 0),
            "focus": [str(q)[:90] for q in (w.get("focus") or [])][:3],
            "state": str(w.get("state") or "idle"),
            "found": int(w.get("found") or 0),
        })
    return out
