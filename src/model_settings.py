# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2476` — an admin's generation settings for one model.

Settings > Models > Added Models lets an admin give a model its own
temperature and top-p. They live on the endpoint row that serves the model
(`ModelEndpoint.model_settings`, JSON keyed by model id, beside
`pinned_models`), are written only through the endpoint's models PATCH
(`routes/model_routes.update_hidden_models`, an operator's), and are read at
call time by the three model doors in `src/llm_core.py`.

**What wins.** Highest first:

1. A temperature the person chose in their preset (`explicit_params`, `P2-13`).
2. A temperature the caller asked for that is not the default. Background
   jobs ask for 0, 0.2 or 0.4 on purpose and keep it.
3. The admin's value for this model.
4. A family profile (the local MiniMax clamp), which a value from 3 is named
   as chosen to, so it is not clamped away.
5. The default, 1.0.

A provider's own rule always applies last (the Anthropic ceiling, models that
take no temperature), because the payload builders run after this.

**The cost, as `explicit_sampling_params` states its own:** a caller that
asks for exactly 1.0 on purpose cannot be told from one that asked for nothing,
so on a model with an admin value it gets the admin's value. Nothing in the
tree asks for 1.0 on purpose; the door's own default is 1.0.

**Two endpoints on one address** that both hold a value for the same model
are ambiguous: neither applies, and the PATCH that makes the second one says
so in its answer.
"""

from __future__ import annotations

import json
import math
import time
from typing import Any, Dict, Iterable, Optional, Tuple

DEFAULT_TEMPERATURE = 1.0

# Field -> (lowest, highest, highest is included). Ranges every provider that
# takes the field accepts; a provider's tighter ceiling still applies later.
FIELDS: Dict[str, Tuple[float, float]] = {
    "temperature": (0.0, 2.0),
    "top_p": (0.0, 1.0),
}

# `B2477`. Whole-number fields: field -> (lowest, highest), both included. The
# context window is the admin's statement of what the server holds for this
# model; it is read as the window itself (`model_context`, basis `admin_set`),
# so it reaches the agent's budget and Ollama's `num_ctx`.
INT_FIELDS: Dict[str, Tuple[int, int]] = {
    "context_window": (512, 10_000_000),
}

_CACHE_SECONDS = 15.0
_cache: Dict[str, Any] = {"at": 0.0, "rows": None}


class ModelSettingError(ValueError):
    """A setting the validator refused, with the field it was about."""

    def __init__(self, field: str, message: str):
        super().__init__(message)
        self.field = field


def _number(field: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ModelSettingError(field, f"{field} must be a number")
    value = float(value)
    if math.isnan(value) or math.isinf(value):
        raise ModelSettingError(field, f"{field} must be a finite number")
    low, high = FIELDS[field]
    if value < low or value > high:
        raise ModelSettingError(field, f"{field} must be between {low:g} and {high:g}")
    if field == "top_p" and value == 0.0:
        raise ModelSettingError(field, "top_p must be above 0")
    return value


def _whole_number(field: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ModelSettingError(field, f"{field} must be a whole number")
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value) or value != int(value):
            raise ModelSettingError(field, f"{field} must be a whole number")
        value = int(value)
    low, high = INT_FIELDS[field]
    if value < low or value > high:
        raise ModelSettingError(field, f"{field} must be between {low:,} and {high:,}")
    return value


def validate_entry(entry: Any) -> Dict[str, Any]:
    """One model's settings, cleaned. A field set to null is dropped; an
    unknown field is refused by name rather than stored and ignored."""
    if not isinstance(entry, dict):
        raise ModelSettingError("settings", "each model's settings must be an object")
    clean: Dict[str, float] = {}
    for field, value in entry.items():
        if field not in FIELDS and field not in INT_FIELDS:
            raise ModelSettingError(str(field), f"{field} is not a setting a model can have")
        if value is None:
            continue
        clean[field] = (_whole_number(field, value) if field in INT_FIELDS
                        else _number(field, value))
    return clean


def validate(settings: Any) -> Dict[str, Dict[str, float]]:
    """The whole `model_settings` value for one endpoint: model id -> entry.
    A model whose entry ends up empty is left out."""
    if not isinstance(settings, dict):
        raise ModelSettingError("settings", "settings must be an object keyed by model id")
    out: Dict[str, Dict[str, float]] = {}
    for model, entry in settings.items():
        model_id = str(model or "").strip()
        if not model_id:
            raise ModelSettingError("settings", "a model id cannot be empty")
        clean = validate_entry(entry)
        if clean:
            out[model_id] = clean
    return out


def parse_stored(raw: Optional[str]) -> Dict[str, Dict[str, float]]:
    """The column as stored. A value that no longer validates is read as none,
    so a hand-edited row never sends a bad number."""
    if not raw:
        return {}
    try:
        return validate(json.loads(raw))
    except (ValueError, TypeError):
        return {}


def invalidate() -> None:
    """Forget the rows read, after a PATCH changed one."""
    _cache["at"] = 0.0
    _cache["rows"] = None


def _rows() -> Iterable[Any]:
    import sys
    if "core.database" not in sys.modules:
        # As `model_context._matching_endpoint`: a process that never loaded
        # the database (a script, a unit test) has no endpoint rows to read.
        return []
    now = time.monotonic()
    rows = _cache.get("rows")
    if rows is not None and now - _cache["at"] < _CACHE_SECONDS:
        return rows
    from src.model_context import _enabled_endpoint_rows, _normalize_base_for_compare
    rows = []
    for ep in _enabled_endpoint_rows():
        stored = parse_stored(getattr(ep, "model_settings", None))
        if stored:
            rows.append((getattr(ep, "id", None),
                         _normalize_base_for_compare(getattr(ep, "base_url", "") or ""),
                         stored))
    _cache["rows"], _cache["at"] = rows, now
    return rows


def matching_entries(url: str, model: str) -> list:
    """Every (endpoint id, entry) for *model* on an endpoint *url* is under."""
    from src.model_context import _normalize_base_for_compare
    target = _normalize_base_for_compare(url)
    if not target or not model:
        return []
    found = []
    for ep_id, base, stored in _rows():
        if base and (target == base or target.startswith(base + "/")) and model in stored:
            found.append((ep_id, stored[model]))
    return found


def settings_for(url: str, model: str) -> Dict[str, float]:
    """The admin's settings for *model* at *url*; empty when there are none,
    when they cannot be read, or when two endpoints on the address disagree."""
    try:
        found = matching_entries(url, model)
    except Exception:   # noqa: BLE001 — an unreadable table is no settings
        return {}
    if len(found) != 1:
        return {}
    return dict(found[0][1])


def context_window_for(url: str, model: str) -> int:
    """`B2477`. The window the admin set for *model* at *url*, or 0 for none
    (or when two endpoints on the address disagree, as `settings_for`)."""
    value = settings_for(url, model).get("context_window")
    return int(value) if isinstance(value, int) and not isinstance(value, bool) else 0


def resolve(url: str, model: str, temperature: Any,
            explicit_params=frozenset()) -> Tuple[Any, frozenset, Dict[str, float]]:
    """``(temperature, explicit_params, settings)`` for one call.

    The temperature is the admin's when nobody chose one (see the module's
    order); it is then named in ``explicit_params`` so a family profile keeps
    it. ``settings`` is the model's whole entry, for the payload builders and
    the receipt."""
    explicit = frozenset(explicit_params or ())
    settings = settings_for(url, model)
    if not settings:
        return temperature, explicit, {}
    if "temperature" in settings and "temperature" not in explicit:
        try:
            defaulted = temperature is None or float(temperature) == DEFAULT_TEMPERATURE
        except (TypeError, ValueError):
            defaulted = False
        if defaulted:
            temperature = settings["temperature"]
            explicit = explicit | {"temperature"}
    return temperature, explicit, settings


def apply_to_payload(payload: Dict[str, Any], url: str, model: str, *,
                     ollama_native: bool = False) -> None:
    """Put the model's top-p into a payload this door is about to send: into
    ``options`` on Ollama's native API, at the top level on an
    OpenAI-compatible one. Before any family profile, whose own top-p is a
    default under it."""
    top_p = settings_for(url, model).get("top_p")
    if top_p is None:
        return
    if ollama_native:
        payload.setdefault("options", {})["top_p"] = top_p
    else:
        payload["top_p"] = top_p


__all__ = ["FIELDS", "INT_FIELDS", "ModelSettingError", "apply_to_payload",
           "context_window_for", "invalidate",
           "matching_entries", "parse_stored", "resolve", "settings_for",
           "validate", "validate_entry"]
