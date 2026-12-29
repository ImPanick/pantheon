# SPDX-License-Identifier: AGPL-3.0-or-later
"""The conversation a web search comes from (`B3081`).

"Look up server cooling" means racks in one chat and a restaurant kitchen in
another. The search only ever saw the query, so it could not tell, and the
words a model wrote into the query were sent as they were, a private address
or the name of the person's own machine included.

`bind` puts the run's conversation where the search tools can read it, for one
tool call (the same shape as `active_plan`). What is read here decides which
results are kept; `services/search/relevance.py` says the little that may go
into a query.
"""

from __future__ import annotations

import inspect
from contextvars import ContextVar
from typing import Any, Iterable, Optional, Tuple

# The newest turns say what is being talked about; older ones say what was.
TURNS = 8
CHARS_A_TURN = 1500

_subject: ContextVar[Tuple[str, str]] = ContextVar("pantheon_search_subject", default=("", ""))


def _text(message: Any) -> Tuple[str, str]:
    """``(role, text)`` of what a person or the model said; ("", "") for
    anything else (a tool's output, a page, a system note)."""
    get = message.get if isinstance(message, dict) else lambda k, d=None: getattr(message, k, d)
    role = str(get("role") or "")
    meta = get("metadata") or {}
    if role not in ("user", "assistant") or (isinstance(meta, dict) and meta.get("trusted") is False):
        return "", ""
    content = get("content")
    if isinstance(content, list):
        content = " ".join(str(p.get("text") or "") for p in content
                           if isinstance(p, dict) and p.get("type") == "text")
    text = str(content or "").strip()
    if text.startswith("[Tool execution results]"):
        return "", ""
    return role, text


def read(messages: Iterable[Any], newest: str = "") -> Tuple[str, str]:
    """``(what the person typed last, the conversation, oldest first)``."""
    said = [m for m in (_text(m) for m in messages or []) if m[1]]
    typed = newest or next((t for role, t in reversed(said) if role == "user"), "")
    turns = [t[:CHARS_A_TURN] for _role, t in said[-TURNS:]]
    if newest and newest[:CHARS_A_TURN] not in turns:
        turns.append(newest[:CHARS_A_TURN])
    return typed, "\n".join(turns)


def bind(messages: Iterable[Any]) -> None:
    """Bind the run's conversation for the tool call about to run."""
    _subject.set(read(messages))


def conversation() -> str:
    return _subject.get()[1]


def for_outside(text: str, owner: Optional[str]) -> str:
    """``text`` a model wrote, without what must not reach a search engine:
    private addresses, keys, and names from the person's own map, unless the
    person typed it in the message being answered."""
    from services.search.relevance import keep_private, private_names
    return keep_private(text, typed=_subject.get()[0], names=private_names(owner))


def takes(search: Any, name: str) -> bool:
    """Whether a search function takes this argument; a stand-in may not."""
    try:
        return name in inspect.signature(search).parameters
    except (TypeError, ValueError):
        return False
