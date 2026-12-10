# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Limits card's report: every instance-wide limit, its effective value, and
the layer that decided it. `B2511`, re-opening `P12-07`.

`P12-07` was closed as a deliberate defer by `D-2026-10-17-02` §5 — "re-open
the phase, not the row, when a second account exists". Multi-user is real now,
and the limits in `src.settings.LIMIT_RANGES` (eleven byte caps, two throttle
pairs plus the upload pace, eight character budgets, files per request) had an
API — `POST /api/auth/settings` writes and clamps them — and no front door. This
module is what `GET /api/auth/settings/limit-sources` returns, so the card can
show, for each key, **the stored value, the effective value now, the layer that
decided it, and the floor and ceiling** (the shape `ROADMAP.md`'s "What
`P12-07` must offer" paragraph sets).

**Nothing here resolves a limit.** Each row asks the resolver its enforcing code
asks (`Law 7`, `Law 14`): `upload_limits.resolve_byte_limit_with_source` and
`resolve_byte_cap` for the byte caps, `resolve_upload_rate_detail` for the
upload pace, `resolve_max_files_per_request`, `context_budget`'s two
`*_detail` resolvers, and each auth `RateLimiter`'s own `effective_detail`. The
three limiters are locals inside `routes.auth_routes.setup_auth_routes`, so the
route hands them in — the one thing only the route has.

**The report is instance-wide** (`owner=None`): no role layer is consulted, so
`source` is one of `"setting"`, `"env"` (with `env_name`) or `"default"`. The
short names are `limit_policy`'s, mapped by its one translator
(`_short_source`) rather than a second one here.

A malformed environment value raises in the byte-cap resolvers by contract
(`read_byte_limit_env`). One bad variable must not blank the whole card, so it
is caught per row and reported on that row as `error`.

Imports of the resolvers are function-local: `src/upload_limits.py` imports
FastAPI, and `src/agent_tools/admin_tools.py` imports this module for its labels.
"""
from __future__ import annotations

import logging
import os
from typing import Any, Iterable, Optional

logger = logging.getLogger(__name__)

# The four headings, in the order the card draws them.
LIMIT_GROUPS: dict[str, str] = {
    "uploads": "Uploads",
    "upload_pace": "Upload pace",
    "sign_in": "Sign-in throttles",
    "message": "What goes into a message",
}

# The byte caps' and throttles' labels. The context and skill budgets already
# have theirs in `src/context_budget.py` and are read from there, not restated.
# The six sign-in labels are also the words `static/index.html` puts beside
# those controls and the words the agent's refusal sends a person to
# (`admin_tools._SELF_RESTRAINT_WHERE`); a test holds the three together.
_LABELS: dict[str, str] = {
    "chat_upload_max_bytes": "One file attached to a chat message",
    "gallery_upload_max_bytes": "One image added to the gallery",
    "gallery_transform_upload_max_bytes": "One image sent to a gallery edit, such as upscaling",
    "personal_upload_max_bytes": "One document added to the knowledge index",
    "email_compose_upload_max_bytes": "One attachment on an email you write",
    "stt_max_audio_bytes": "One recording sent for transcription",
    "memory_import_max_bytes": "A memory import file",
    "backup_import_max_bytes": "A backup file being restored",
    "ics_max_bytes": "A calendar (.ics) file being imported",
    "font_upload_max_bytes": "One custom font file",
    "tts_cache_max_bytes": "Spoken replies kept on disk, oldest removed first",
    "upload_rate_limit": "Files one address may upload per window",
    "upload_rate_window_seconds": "Upload window, in seconds",
    "upload_max_files_per_request": "Files in one upload",
    "auth_login_rate_limit": "Sign-in attempts per address",
    "auth_login_rate_window_seconds": "Sign-in window, in seconds",
    "auth_signup_rate_limit": "Account sign-ups per address",
    "auth_signup_rate_window_seconds": "Sign-up window, in seconds",
    "auth_setup_rate_limit": "First-run setup attempts per address",
    "auth_setup_rate_window_seconds": "Setup window, in seconds",
}

# Row order inside each group. Every `LIMIT_RANGES` key is in exactly one of
# these — `tests/test_the_limits_card.py` asserts it against the table, so a key
# added there without a row here fails rather than going missing from the card.
_ORDER: dict[str, tuple[str, ...]] = {
    "uploads": (
        "chat_upload_max_bytes", "gallery_upload_max_bytes",
        "gallery_transform_upload_max_bytes", "personal_upload_max_bytes",
        "email_compose_upload_max_bytes", "stt_max_audio_bytes",
        "memory_import_max_bytes", "backup_import_max_bytes", "ics_max_bytes",
        "font_upload_max_bytes", "tts_cache_max_bytes",
    ),
    # Together, because a files-per-request above the rate limit 429s part-way
    # through a batch the 400 would have refused whole (`P12-02`).
    "upload_pace": (
        "upload_rate_limit", "upload_rate_window_seconds",
        "upload_max_files_per_request",
    ),
    "sign_in": (
        "auth_login_rate_limit", "auth_login_rate_window_seconds",
        "auth_signup_rate_limit", "auth_signup_rate_window_seconds",
        "auth_setup_rate_limit", "auth_setup_rate_window_seconds",
    ),
    "message": (
        "context_attachment_total_chars", "context_text_file_chars",
        "context_log_file_chars", "context_pdf_extract_chars",
        "context_office_inline_chars", "context_pdf_inline_chars",
        "context_skill_index_chars", "context_skill_body_chars",
    ),
}

# The env-carrying byte caps that live outside `BYTE_LIMITS`, owned by the
# modules that enforce them. Their variables are spelled out at the call below,
# which is where `.pantheon/check-env-declared.py` reads a byte cap's name.
_OWN_MODULE_BYTE_CAPS = ("backup_import_max_bytes", "tts_cache_max_bytes")


def limit_label(key: str) -> str:
    """The words a person sees beside `key`'s control."""
    if key in _LABELS:
        return _LABELS[key]
    from src.context_budget import CONTEXT_BUDGET_LABELS, PROMPT_BUDGET_LABELS
    if key in CONTEXT_BUDGET_LABELS:
        return CONTEXT_BUDGET_LABELS[key]
    if key in PROMPT_BUDGET_LABELS:
        return PROMPT_BUDGET_LABELS[key]
    return key


def limit_unit(key: str) -> str:
    """`bytes`, `chars`, `seconds` or `count` — one reading per key (`Law 10`)."""
    if key.endswith("_bytes"):
        return "bytes"
    if key.endswith("_chars"):
        return "chars"
    if key.endswith("_seconds"):
        return "seconds"
    return "count"


def limit_keys_in_order() -> list[tuple[str, str]]:
    """`(group, key)` for every row, in the order the card draws them."""
    return [(group, key) for group in LIMIT_GROUPS for key in _ORDER[group]]


def _stored(key: str) -> Optional[int]:
    """The instance setting as it sits in the store, or `None` when unset.

    Every `LIMIT_RANGES` key ships `None`, so "stored" and "explicit" are the
    same question here — `setting_is_explicit` is still the one asked, because
    it is what the resolvers ask. A value the resolver would ignore (not a whole
    number) is reported as unset, because it is.
    """
    from src.settings import get_setting, setting_is_explicit
    try:
        if not setting_is_explicit(key):
            return None
        raw = get_setting(key)
    except Exception:
        return None
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def _env_name(key: str) -> Optional[str]:
    """The `PANTHEON_*` variable that can set `key`, or `None` for settings-only."""
    from src.upload_limits import BYTE_LIMITS
    if key in BYTE_LIMITS:
        return BYTE_LIMITS[key][0]
    if key == "backup_import_max_bytes":
        return "PANTHEON_BACKUP_IMPORT_MAX_BYTES"
    if key == "tts_cache_max_bytes":
        return "PANTHEON_TTS_CACHE_MAX_BYTES"
    return None


def _byte_cap_default(key: str) -> int:
    """The built-in default of one byte cap, from the module that owns it."""
    from src.upload_limits import (
        BYTE_LIMITS,
        DEFAULT_BACKUP_IMPORT_MAX_BYTES,
        DEFAULT_TTS_CACHE_MAX_BYTES,
    )
    if key in BYTE_LIMITS:
        return BYTE_LIMITS[key][1]
    return {"backup_import_max_bytes": DEFAULT_BACKUP_IMPORT_MAX_BYTES,
            "tts_cache_max_bytes": DEFAULT_TTS_CACHE_MAX_BYTES}[key]


def _byte_cap(key: str) -> tuple[int, str]:
    """`(value, long source)` for one byte cap, through the resolver its route asks."""
    from src.upload_limits import (
        BYTE_LIMITS,
        resolve_byte_cap,
        resolve_byte_limit_with_source,
    )
    if key in BYTE_LIMITS:
        return resolve_byte_limit_with_source(key)
    if key == "backup_import_max_bytes":
        return resolve_byte_cap(
            key, "PANTHEON_BACKUP_IMPORT_MAX_BYTES", _byte_cap_default(key))
    if key == "tts_cache_max_bytes":
        return resolve_byte_cap(
            key, "PANTHEON_TTS_CACHE_MAX_BYTES", _byte_cap_default(key))
    raise KeyError(f"{key} is not a byte cap")


# The one byte cap whose enforcing code keeps running on its built-in default
# when its variable will not parse (`B63`: `TTSService.__init__` and
# `_cache_limit_bytes` both catch the `ValueError`). Every other byte cap's bad
# variable stops the process at boot (`upload_limits`' import-time constants),
# so for those an error row is the honest answer and a number would be a guess.
_KEEPS_DEFAULT_ON_BAD_ENV = frozenset({"tts_cache_max_bytes"})


def _limiters_by_key(limiters: Iterable[Any]) -> dict[str, tuple[Any, str]]:
    """`settings key -> (limiter, "max_requests" | "window_seconds")`."""
    found: dict[str, tuple[Any, str]] = {}
    for limiter in limiters or ():
        if getattr(limiter, "limit_key", None):
            found[limiter.limit_key] = (limiter, "max_requests")
        if getattr(limiter, "window_key", None):
            found[limiter.window_key] = (limiter, "window_seconds")
    return found


def _error_sentence(exc: Exception, env_name: Optional[str]) -> str:
    """What the card says when a row did not resolve, without the exception's text."""
    if isinstance(exc, LookupError):
        return "This server did not hand this limit to the report."
    if env_name and os.environ.get(env_name) is not None:
        return f"{env_name} must be a whole number above 0"
    return "The stored value must be a whole number above 0"


def limit_panel_report(*, auth_limiters: Iterable[Any] = ()) -> dict:
    """`{"groups": [...], "rows": [...]}` — one row per `LIMIT_RANGES` key.

    A row is `{key, label, group, unit, min, max, stored, effective, source,
    env_name, env_set, default, clamped, held_to, error}`:

    * `stored` — the instance setting, or `None` when nothing is stored;
    * `effective` — the number in force now, or `None` when `error` says why not;
    * `source` — `"setting"`, `"env"` or `"default"`: the layer that decided it;
    * `env_name` — the variable that can set it, or `None` for a settings-only key;
      `env_set` — whether that variable holds anything, so the card can say a
      stored value is beating it;
    * `default` — the built-in default, what clearing the setting falls back to
      when no variable is set;
    * `held_to` — for a per-file character budget cut to the message total, the
      key that cut it (`context_attachment_total_chars`), else `None`.

    `auth_limiters` are the route's `RateLimiter` objects; a sign-in row whose
    limiter was not handed in says so in `error` rather than inventing a number.
    """
    from src.context_budget import (
        CONTEXT_BUDGET_CEILING,
        CONTEXT_BUDGETS,
        PROMPT_BUDGETS,
        resolve_context_budget_detail,
        resolve_prompt_budget_detail,
    )
    from src.limit_policy import _short_source
    from src.settings import LIMIT_RANGES
    from src.upload_limits import (
        DEFAULT_MAX_FILES_PER_REQUEST,
        DEFAULT_UPLOAD_RATE_LIMIT,
        DEFAULT_UPLOAD_RATE_WINDOW_SECONDS,
        resolve_max_files_per_request,
        resolve_upload_rate_detail,
    )

    limiters = _limiters_by_key(auth_limiters)
    ceiling = None
    rows: list[dict] = []
    for group, key in limit_keys_in_order():
        low, high = LIMIT_RANGES[key]
        env_name = _env_name(key)
        row: dict[str, Any] = {
            "key": key, "label": limit_label(key), "group": group,
            "unit": limit_unit(key), "min": low, "max": high,
            "stored": _stored(key), "effective": None, "source": None,
            "env_name": env_name,
            "env_set": bool(env_name and (os.environ.get(env_name) or "").strip()),
            "default": None, "clamped": False,
            "held_to": None, "error": None,
        }
        try:
            if group == "uploads":
                row["default"] = _byte_cap_default(key)
                value, long_source = _byte_cap(key)
                row.update(effective=value,
                           source=_short_source(long_source, env_name))
            elif key in ("upload_rate_limit", "upload_rate_window_seconds"):
                value, long_source, clamped = resolve_upload_rate_detail(key)
                row.update(effective=value, clamped=clamped,
                           source=_short_source(long_source, None),
                           default=(DEFAULT_UPLOAD_RATE_LIMIT
                                    if key == "upload_rate_limit"
                                    else DEFAULT_UPLOAD_RATE_WINDOW_SECONDS))
            elif key == "upload_max_files_per_request":
                resolved = resolve_max_files_per_request()
                row.update(effective=resolved.value, source=resolved.source,
                           clamped=resolved.clamped,
                           default=DEFAULT_MAX_FILES_PER_REQUEST)
            elif group == "sign_in":
                if key not in limiters:
                    raise LookupError(
                        "This server did not hand its sign-in throttle to the report.")
                limiter, half = limiters[key]
                detail = limiter.effective_detail()[half]
                row.update(effective=detail["value"], clamped=detail["clamped"],
                           default=detail["default"],
                           source=_short_source(detail["source"], None))
            elif key in CONTEXT_BUDGETS:
                if ceiling is None:
                    ceiling = resolve_context_budget_detail(CONTEXT_BUDGET_CEILING)
                resolved = resolve_context_budget_detail(key, ceiling=ceiling)
                row.update(effective=resolved.value, source=resolved.source,
                           clamped=resolved.clamped,
                           default=CONTEXT_BUDGETS[key])
                if (key != CONTEXT_BUDGET_CEILING and resolved.clamped
                        and resolved.value == ceiling.value):
                    row["held_to"] = CONTEXT_BUDGET_CEILING
            elif key in PROMPT_BUDGETS:
                resolved = resolve_prompt_budget_detail(key)
                row.update(effective=resolved.value, source=resolved.source,
                           clamped=resolved.clamped, default=PROMPT_BUDGETS[key])
            else:  # pragma: no cover - `_ORDER` and `LIMIT_RANGES` are tested equal
                raise LookupError(f"{key} has no resolver on this card.")
        except (ValueError, LookupError) as exc:
            # Code scanning alert 588: the row carries a sentence this module
            # writes, never the exception's own text, which goes to the log.
            logger.info("limit panel: %s did not resolve: %s", key, exc)
            row["error"] = _error_sentence(exc, env_name)
            row["effective"] = None
            if key in _KEEPS_DEFAULT_ON_BAD_ENV and row["stored"] is None:
                row.update(effective=row["default"], source="default")
                rows.append(row)
                continue
            # The layer that would have answered, in the resolvers' order, so
            # the card can name the variable that will not parse.
            raw = os.environ.get(env_name) if env_name else None
            if row["stored"] is not None:
                row["source"] = "setting"
            elif raw is not None and raw.strip():
                row["source"] = "env"
            else:
                row["source"] = "default"
        rows.append(row)
    return {
        "groups": [{"id": gid, "label": label} for gid, label in LIMIT_GROUPS.items()],
        "rows": rows,
    }
