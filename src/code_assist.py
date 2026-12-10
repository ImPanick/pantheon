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

**Tab completions** (`complete`, `code-ide` P16, `B2336`): ghost text at the
cursor from the person's own fill-in-the-middle model, sent only what their
editor holds before and after the cursor. Off until a model is picked: the
person's own pick, or the admin's default (`code_complete_default`, a shared
endpoint). An OpenAI-style endpoint is asked on `/completions` with a
`suffix`; one that refuses that, and every other kind, is asked through chat.

**Next-edit jumps** (`next_edit`, `code-ide` P31, `B2521`): when the editor's
own guess (a rename carried on) finds nothing, the same model is asked for the
one next place the person's last edits call for, sent only numbered lines
around the cursor and those edits. Its answer counts only if the text it
names is on the line it names.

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
from typing import Any, Dict, List, Optional, Tuple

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


# ── Tab completions (P16, `B2336`) ─────────────────────────────────────


DEFAULT_KEY = "code_complete_default"
PREFIX_MAX = 8000       # what is before the cursor, kept nearest it
SUFFIX_MAX = 2000       # and after it
COMPLETE_MAX_TOKENS = 128
COMPLETE_TIMEOUT = 20
GHOST_MAX = 2000        # characters of ghost text, at most
_CHAT_ONLY: Dict[str, float] = {}   # chat URL -> when its `/completions` refused
_CHAT_ONLY_FOR = 3600.0


def split_pick(raw: Any) -> Tuple[str, str]:
    """`"endpoint_id|model"` → `(endpoint_id, model)`; `("", "")` for none."""
    if not isinstance(raw, str) or "|" not in raw:
        return "", ""
    ep, _, model = raw.partition("|")
    return ep.strip(), model.strip()


def checked_default(raw: Any) -> str:
    """The admin's default completion model, as stored: empty, or a shared
    endpoint and one of its models (`endpoint_id|model`). Raises `ValueError`."""
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return ""
    if not isinstance(raw, str) or len(raw) > 400:
        raise ValueError(f"{DEFAULT_KEY} is “endpoint id|model”, or empty for none.")
    ep_id, model = split_pick(raw)
    if not ep_id or not model:
        raise ValueError(f"{DEFAULT_KEY} is “endpoint id|model”, or empty for none.")
    from core.database import ModelEndpoint, SessionLocal
    db = SessionLocal()
    try:
        ep = db.query(ModelEndpoint).filter(ModelEndpoint.id == ep_id).first()
        if ep is None:
            raise ValueError("That endpoint is not one Pantheon knows.")
        if ep.owner:
            raise ValueError("Pick a shared endpoint for everyone's default: this one is one "
                             "person's own, and nobody else may use it.")
    finally:
        db.close()
    return f"{ep_id}|{model}"


def default_pick() -> Tuple[str, str]:
    try:
        from src.settings import get_setting
        return split_pick(get_setting(DEFAULT_KEY, ""))
    except Exception:
        return "", ""


def fim_url(chat_url: str) -> Optional[str]:
    """The `/completions` URL beside an OpenAI-style chat URL; None for any
    other kind of endpoint, which is asked through chat."""
    tail = "/chat/completions"
    if not chat_url.endswith(tail) or chat_url in _CHAT_ONLY:
        return None
    return chat_url[: -len(tail)] + "/completions"


class FimRefused(Exception):
    """The endpoint has no `/completions` with a suffix (4xx)."""


async def _fim_call(url: str, model: str, headers: Dict[str, str], prefix: str, suffix: str, *,
                    max_tokens: int, timeout: int) -> str:
    """One fill-in-the-middle request (tests replace it). It goes out through
    the model call's own door, `httpx_post_kimi_aware_async` on the routed
    client, like every other completion: routed, not paced (`Law 16`)."""
    from src.llm_core import _client_for, httpx_post_kimi_aware_async
    body = {"model": model, "prompt": prefix, "suffix": suffix, "max_tokens": max_tokens,
            "temperature": 0.1, "stream": False}
    r = await httpx_post_kimi_aware_async(_client_for(url), url, headers, json=body, timeout=timeout)
    if r.status_code in (400, 404, 405, 415, 422, 501):
        raise FimRefused(f"{r.status_code}")
    r.raise_for_status()
    data = r.json()
    choice = (data.get("choices") or [{}])[0]
    return str(choice.get("text") or "")


def complete_messages(*, path: str, prefix: str, suffix: str) -> list:
    """What a chat model is sent when the endpoint has no fill-in-the-middle."""
    system = ("You complete code in an editor. You are given the file's path and the text "
              "before and after the cursor. Reply with only the text to insert at the cursor: "
              "usually the rest of the line, at most a few lines. No explanation, no code "
              "fence, nothing that is already after the cursor. If nothing fits, reply "
              "with nothing.")
    user = "\n".join([f"File: {path}", "Before the cursor:", "<<<", prefix, ">>>",
                       "After the cursor:", "<<<", suffix, ">>>"])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def trim_ghost(text: str, suffix: str) -> str:
    """The ghost as shown: no reasoning block or fence, not the text that is
    already after the cursor, at most `GHOST_MAX` characters."""
    out = clean_answer(text)
    head = suffix.split("\n", 1)[0]
    if head.strip() and out.endswith(head):
        out = out[: -len(head)]
    return out[:GHOST_MAX]


async def complete(owner: str, *, endpoint_id: Any = "", model: Any = "", path: str,
                   prefix: Any, suffix: Any = "") -> Dict[str, Any]:
    """Ghost text for the cursor: `{text, model, charged}`. With no model of
    the person's and no admin default, `AssistError(409)`: completions are off."""
    prefix = _str(prefix, 10 * PREFIX_MAX, "prefix")[-PREFIX_MAX:]
    suffix = _str(suffix, 10 * SUFFIX_MAX, "suffix")[:SUFFIX_MAX]
    ep_id = str(endpoint_id or "").strip()
    mid = str(model or "").strip()
    if not ep_id or not mid:
        ep_id, mid = default_pick()
    if not ep_id or not mid:
        raise AssistError(409, "Tab completions are off: pick a model for them in the "
                               "editor's settings.")
    url, mid, headers = await asyncio.to_thread(resolve, owner, ep_id, mid)
    await asyncio.to_thread(spend_check, owner, url)
    raw, sent = "", ""
    fim = fim_url(url)
    try:
        if fim:
            try:
                raw = await _fim_call(fim, mid, headers, prefix, suffix,
                                      max_tokens=COMPLETE_MAX_TOKENS, timeout=COMPLETE_TIMEOUT)
                sent = prefix + suffix
            except FimRefused:
                import time as _t
                _CHAT_ONLY[url] = _t.time()
                fim = None
        if not fim:
            messages = complete_messages(path=path, prefix=prefix, suffix=suffix)
            raw = await _call(url, mid, headers, messages, max_tokens=COMPLETE_MAX_TOKENS,
                              timeout=COMPLETE_TIMEOUT)
            sent = "".join(m["content"] for m in messages)
    except AssistError:
        raise
    except Exception as e:  # the model's own failure, said plainly
        logger.info("completion failed: %s", type(e).__name__)
        raise AssistError(502, f"{mid} didn't answer: {str(e)[:200]}")
    _forget_refusals()
    charged = await asyncio.to_thread(charge, owner, url, tokens_for(sent, str(raw or "")))
    return {"text": trim_ghost(str(raw or ""), suffix), "model": mid, "charged": charged}


# ── next-edit jumps (P31, `B2521`) ─────────────────────────────────────

NEXT_MAX_TOKENS = 160
NEXT_LINES_MAX = 81          # the window the editor sends, around the cursor
NEXT_LINE_CHARS = 400        # one line of it, at most
NEXT_EDITS_MAX = 6


def _next_window(lines: Any, first: Any, cursor: Any) -> Tuple[List[str], int, int]:
    if not isinstance(lines, list) or not lines or len(lines) > NEXT_LINES_MAX:
        raise AssistError(400, f"“lines” is a list of 1 to {NEXT_LINES_MAX} lines.")
    if not all(isinstance(x, str) for x in lines):
        raise AssistError(400, "“lines” is a list of lines of text.")
    try:
        first, cursor = int(first), int(cursor)
    except (TypeError, ValueError):
        raise AssistError(400, "“first” and “cursor” are line numbers.")
    if first < 1 or not first <= cursor < first + len(lines):
        raise AssistError(400, "“cursor” is a line inside the lines sent.")
    return [x[:NEXT_LINE_CHARS] for x in lines], first, cursor


def _next_edits(edits: Any) -> List[Dict[str, Any]]:
    if edits is None:
        return []
    if not isinstance(edits, list) or len(edits) > NEXT_EDITS_MAX:
        raise AssistError(400, f"“edits” is a list of at most {NEXT_EDITS_MAX}.")
    out = []
    for e in edits:
        if not isinstance(e, dict):
            raise AssistError(400, "Each edit is {was, now, line}.")
        out.append({"was": _str(e.get("was"), 200, "was"), "now": _str(e.get("now"), 200, "now"),
                    "line": int(e.get("line") or 0) if str(e.get("line") or "0").isdigit() else 0})
    return out


def next_messages(*, path: str, lines: List[str], first: int, cursor: int,
                  edits: List[Dict[str, Any]]) -> list:
    """What the model is sent for one next edit."""
    system = ("You predict the next edit a person will make in a code editor, from the "
              "edits they just made. You are given the file's path, their last edits "
              "(each word as it was and as it is now, with its line), and numbered lines "
              "around the cursor. If one more place in these lines plainly needs a matching "
              "change, reply with one JSON object and nothing else: "
              '{"line": <its line number>, "find": "<the exact text on that line to change>", '
              '"replace": "<what it becomes>"}. Keep "find" short: the word or the few '
              "characters that change. If nothing plainly needs changing, reply with {}.")
    numbered = [f"{first + i:>5}| {text}" for i, text in enumerate(lines)]
    done = [f"- line {e['line']}: “{e['was']}” became “{e['now']}”" for e in edits] or ["- (none)"]
    user = "\n".join([f"File: {path}", "Last edits, oldest first:", *done,
                       f"The cursor is on line {cursor}.", "Lines:", *numbered])
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


def parse_next(raw: str, lines: List[str], first: int) -> Optional[Dict[str, Any]]:
    """The model's answer, only if it holds: a line inside the window, text
    that is on that line, and a change that changes something."""
    text = clean_answer(raw).strip()
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        return None
    try:
        got = json.loads(m.group(0))
    except ValueError:
        return None
    if not isinstance(got, dict):
        return None
    line, find, rep = got.get("line"), got.get("find"), got.get("replace")
    if not isinstance(line, int) or isinstance(line, bool) or not isinstance(find, str) \
            or not isinstance(rep, str) or not find or find == rep or len(rep) > GHOST_MAX:
        return None
    if not first <= line < first + len(lines) or find not in lines[line - first]:
        return None
    return {"line": line, "find": find, "replace": rep}


async def next_edit(owner: str, *, endpoint_id: Any = "", model: Any = "", path: str,
                    lines: Any, first: Any, cursor: Any, edits: Any = None) -> Dict[str, Any]:
    """The next place the person's last edits call for: `{jump, model,
    charged}`, `jump` null when the model sees none or answers with text
    that is not there. The same model and allowance as Tab completions."""
    lines, first, cursor = _next_window(lines, first, cursor)
    edits = _next_edits(edits)
    ep_id = str(endpoint_id or "").strip()
    mid = str(model or "").strip()
    if not ep_id or not mid:
        ep_id, mid = default_pick()
    if not ep_id or not mid:
        raise AssistError(409, "Next-edit jumps from a model are off: pick a model for Tab "
                               "completions in the editor's settings.")
    url, mid, headers = await asyncio.to_thread(resolve, owner, ep_id, mid)
    await asyncio.to_thread(spend_check, owner, url)
    messages = next_messages(path=path, lines=lines, first=first, cursor=cursor, edits=edits)
    try:
        raw = await _call(url, mid, headers, messages, max_tokens=NEXT_MAX_TOKENS,
                          timeout=COMPLETE_TIMEOUT)
    except AssistError:
        raise
    except Exception as e:  # the model's own failure, said plainly
        logger.info("next edit failed: %s", type(e).__name__)
        raise AssistError(502, f"{mid} didn't answer: {str(e)[:200]}")
    sent = "".join(m["content"] for m in messages)
    charged = await asyncio.to_thread(charge, owner, url, tokens_for(sent, str(raw or "")))
    return {"jump": parse_next(str(raw or ""), lines, first), "model": mid, "charged": charged}


def _forget_refusals() -> None:
    """An endpoint that refused `/completions` is asked again after an hour
    (it may have been upgraded)."""
    import time as _t
    now = _t.time()
    for k in [k for k, at in _CHAT_ONLY.items() if now - at > _CHAT_ONLY_FOR]:
        _CHAT_ONLY.pop(k, None)


def allowance(owner: str) -> Dict[str, Any]:
    """What the editor's settings show: the admin's default and the person's
    allowance today."""
    ep_id, mid = default_pick()
    return {"default": f"{ep_id}|{mid}" if ep_id and mid else "", "cap": admin_cap(),
            "spent_today": spent_today(owner)}
