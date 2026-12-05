# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code window's own calls to a model (`code-ide` P15, `B2335`).

**Ctrl+K** edits the lines the person picked, in place, with the model they
picked in the Code chat (`inline_edit`). What comes back is not written as
theirs: the editor puts it in the file as a pending change over the lines as
they were (`code_pending.note_inline`), with the same Accept and Deny, so a
Deny's reason goes back to the model and it tries again on the same lines.

The model is always one of the person's own endpoints (`resolve`: their rows
and the shared ones, never another person's key), and what it is sent is only
what the person's own editor holds: the lines, and a little of the file around
them. Nothing is read from the workstation here.

**Paid models are budgeted** (`spend_check`, `charge`). A local model has no
cap. An endpoint that is API-billed (`src/apollo/budget.billed`, the one
locality answer) counts every call against the person's daily allowance,
`code_assist_daily_token_cap` (admin setting; 0 is no cap). Tokens are
counted as the characters sent and received over four, rounded up: every
endpoint reports characters, not every one reports tokens.
"""
from __future__ import annotations

import asyncio
import datetime as _dt
import json
import logging
import os
import re
import threading
from typing import Any, Dict, Optional, Tuple

logger = logging.getLogger(__name__)

CAP_KEY = "code_assist_daily_token_cap"
CAP_DEFAULT = 500_000
CAP_RANGE = (0, 1_000_000_000)

ASK_MAX = 2000          # what the person asks Ctrl+K for
TEXT_MAX = 60_000       # the lines picked
AROUND_MAX = 6_000      # the file before and after them, each
REASON_MAX = 2000       # a Deny's reason, sent back with the denied lines
ANSWER_MAX_TOKENS = 4096

_lock = threading.Lock()


class AssistError(Exception):
    """A refusal with the sentence to show and the HTTP status."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


# ── the model ──────────────────────────────────────────────────────────


def resolve(owner: str, endpoint_id: Any, model: Any) -> Tuple[str, str, Dict[str, str]]:
    """`(chat_url, model, headers)` for one of `owner`'s own endpoints (or a
    shared one). Another person's endpoint is not found."""
    from src.auth_helpers import owner_filter
    from core.database import ModelEndpoint, SessionLocal
    from src.endpoint_resolver import build_chat_url, build_headers, resolve_endpoint_runtime

    if not isinstance(model, str) or not model.strip() or len(model) > 300:
        raise AssistError(400, "Pick a model first.")
    if not isinstance(endpoint_id, (str, int)) or str(endpoint_id).strip() in ("", "None"):
        raise AssistError(400, "Pick a model first.")
    db = SessionLocal()
    try:
        q = db.query(ModelEndpoint).filter(ModelEndpoint.is_enabled == True)  # noqa: E712
        q = q.filter(ModelEndpoint.id == str(endpoint_id).strip())
        ep = owner_filter(q, ModelEndpoint, owner).first()
        if ep is None:
            raise AssistError(404, "That model is not one of yours. Pick another.")
        base, key = resolve_endpoint_runtime(ep, owner=owner)
        return build_chat_url(base), model.strip(), build_headers(key, base)
    finally:
        db.close()


async def _call(url: str, model: str, headers: Dict[str, str], messages, *, max_tokens: int,
                timeout: int) -> str:
    """The one seam every model call here goes through (tests replace it)."""
    from src.llm_core import llm_call_async
    return await llm_call_async(url=url, model=model, messages=messages, headers=headers,
                                temperature=0.2, max_tokens=max_tokens, timeout=timeout,
                                thinking=False, workload="foreground")


# ── the budget ─────────────────────────────────────────────────────────


def _usage_path() -> str:
    from src.constants import DATA_DIR
    return os.path.join(DATA_DIR, "code_assist_usage.json")


def admin_cap() -> int:
    try:
        from src.settings import get_setting
        raw = get_setting(CAP_KEY, CAP_DEFAULT)
    except Exception:
        raw = CAP_DEFAULT
    try:
        value = int(raw)
    except (TypeError, ValueError):
        return CAP_DEFAULT
    return max(CAP_RANGE[0], min(CAP_RANGE[1], value))


def _today() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%d")


def _read_usage() -> Dict[str, Any]:
    try:
        with open(_usage_path(), "r", encoding="utf-8") as f:
            got = json.load(f)
        return got if isinstance(got, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def spent_today(owner: str) -> int:
    with _lock:
        row = _read_usage().get(owner) or {}
    return int(row.get("tokens") or 0) if row.get("day") == _today() else 0


def billed(url: str) -> bool:
    from src.apollo.budget import billed as _billed
    return _billed(url)


def spend_check(owner: str, url: str) -> None:
    """Refuse a paid model once the person's allowance for today is used."""
    if not billed(url):
        return
    cap = admin_cap()
    if cap and spent_today(owner) >= cap:
        raise AssistError(429, f"You've used today's {cap:,} tokens on paid models in the Code window. "
                               "Pick a local model, or ask your admin to raise the allowance.")


def tokens_for(*texts: str) -> int:
    chars = sum(len(t or "") for t in texts)
    return (chars + 3) // 4


def charge(owner: str, url: str, tokens: int) -> int:
    """Count `tokens` against `owner` today when `url` is API-billed. Returns
    what was charged (0 for a local model)."""
    if tokens <= 0 or not billed(url):
        return 0
    from core.atomic_io import atomic_write_json
    with _lock:
        data = _read_usage()
        row = data.get(owner) or {}
        if row.get("day") != _today():
            row = {"day": _today(), "tokens": 0}
        row["tokens"] = int(row.get("tokens") or 0) + int(tokens)
        data[owner] = row
        os.makedirs(os.path.dirname(_usage_path()), exist_ok=True)
        atomic_write_json(_usage_path(), data, indent=1)
    return int(tokens)


# ── Ctrl+K ─────────────────────────────────────────────────────────────


_FENCE = re.compile(r"^\s*```[^\n]*\n(.*?)\n?```\s*$", re.S)
_THINK = re.compile(r"<think>.*?</think>\s*", re.S)


def clean_answer(text: str) -> str:
    """The replacement as the model wrote it, without a reasoning block or the
    one code fence a chat model wraps it in."""
    out = _THINK.sub("", str(text or ""))
    m = _FENCE.match(out)
    if m:
        out = m.group(1)
    return out


def _str(value: Any, limit: int, name: str, *, empty: bool = True) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise AssistError(400, f"“{name}” is text.")
    if len(value) > limit:
        raise AssistError(413, f"“{name}” is longer than this can send ({limit:,} characters).")
    if not empty and not value.strip():
        raise AssistError(400, f"Say what “{name}” should be.")
    return value


def inline_messages(*, path: str, ask: str, text: str, before: str, after: str,
                    denied: str = "", reason: str = "") -> list:
    """What the model is sent for one Ctrl+K edit."""
    system = (
        "You edit one part of a file in place, in a code editor. You are given the file's "
        "path, a little of the file before and after the part, the part itself, and what "
        "the person wants. Reply with the new text of the part and nothing else: no "
        "explanation, no code fence, no line numbers. Keep the indentation of the lines "
        "around it. Change only what the request needs. If the part is empty, reply with "
        "the text to insert there."
    )
    lines = [f"File: {path}", "", "Before the part:", "<<<", before[-AROUND_MAX:], ">>>", "",
             "The part:", "<<<", text, ">>>", "", "After the part:", "<<<", after[:AROUND_MAX], ">>>", "",
             f"Request: {ask}"]
    if reason:
        lines += ["", "Your last version of the part was denied. It was:", "<<<", denied, ">>>",
                  f"What's wrong with it: {reason}",
                  "Write a new version of the part that fixes that."]
    return [{"role": "system", "content": system}, {"role": "user", "content": "\n".join(lines)}]


async def inline_edit(owner: str, *, endpoint_id: Any, model: Any, path: str, ask: Any, text: Any,
                      before: Any = "", after: Any = "", denied: Any = "", reason: Any = "") -> Dict[str, Any]:
    """One Ctrl+K edit: `{text, model, charged}`. Raises `AssistError`."""
    ask = _str(ask, ASK_MAX, "ask", empty=False).strip()
    text = _str(text, TEXT_MAX, "text")
    before = _str(before, TEXT_MAX, "before")
    after = _str(after, TEXT_MAX, "after")
    denied = _str(denied, TEXT_MAX, "denied")
    reason = _str(reason, REASON_MAX, "reason").strip()
    url, mid, headers = await asyncio.to_thread(resolve, owner, endpoint_id, model)
    await asyncio.to_thread(spend_check, owner, url)
    messages = inline_messages(path=path, ask=ask, text=text, before=before, after=after,
                               denied=denied, reason=reason)
    try:
        raw = await _call(url, mid, headers, messages, max_tokens=ANSWER_MAX_TOKENS, timeout=120)
    except AssistError:
        raise
    except Exception as e:  # the model's own failure, said plainly
        logger.info("Ctrl+K call failed: %s", e)
        raise AssistError(502, f"{mid} didn't answer: {str(e)[:200]}")
    out = clean_answer(raw)
    sent = "".join(m["content"] for m in messages)
    charged = await asyncio.to_thread(charge, owner, url, tokens_for(sent, str(raw or "")))
    return {"text": out, "model": mid, "charged": charged}
