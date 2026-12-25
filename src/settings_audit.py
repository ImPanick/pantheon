# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which settings a save changed, and who changed them (`B2746`).

`save_settings` and `save_features` are the one door every writer goes
through: the Settings pages, the assistant's `manage_settings`, a restored
backup, Pantheon's own repairs. So the row is written there, from the file as
it was and as it is. It names every key that changed. It gives the old and new
value only where that value cannot be anything but a choice: a switch, a
number, or one of the few words a closed list allows. A key's address, a
prompt, a list, a password or a token is named and never shown.

WHO is `audit_context`: the person behind the request, the assistant acting
for them, or `system` when Pantheon did it on its own.

WHAT IS LEFT OUT: a save that changed nothing. No writer keeps a counter or a
last-seen time in `settings.json` or `features.json` (looked at one by one,
2026-12-25: every caller of `save_settings` stores a choice or a key), so
nothing here is noise and no key is skipped. A writer that needs to store such
a thing belongs in the database, not in the settings.
"""
from __future__ import annotations

from typing import Any, Dict, List

from src import audit_context as ac
from src.settings_scrub import is_secret_key

#: Text settings whose values are one of a short list, so both may be shown.
WORDS = frozenset({
    "server_alert_goals", "workstation_backend", "workstation_network", "workstation_vm_placement",
    "remote_images", "trust_rung", "image_quality", "tts_provider", "stt_provider", "stt_model",
    "voice_chat_pause", "search_provider", "search_safesearch", "research_parallel",
    "reminder_channel",
})

# A row holds this many keys; an import that changes more writes more rows.
_PER_ROW = 40


def _shown(key: str, value: Any) -> bool:
    if is_secret_key(key):
        return False
    if value is None or isinstance(value, (bool, int, float)):
        return True
    return key in WORDS and isinstance(value, str) and len(value) <= 40


def changes(before: Dict[str, Any], after: Dict[str, Any]) -> List[Dict[str, Any]]:
    """`[{setting, from, to}]`, or `[{setting}]` where a value is not shown."""
    out: List[Dict[str, Any]] = []
    for key in sorted(set(before) | set(after)):
        old, new = before.get(key), after.get(key)
        # `==` says 1 is True; a switch stored as a number is a change of form
        # and not of meaning, and is left out with it.
        if old == new:
            continue
        item: Dict[str, Any] = {"setting": str(key)}
        if _shown(key, old) and _shown(key, new):
            item.update({"from": old, "to": new})
        out.append(item)
    return out


def note(store: str, before: Dict[str, Any], after: Dict[str, Any]) -> None:
    """One `settings_change` row (or more, for more than forty keys) if the
    save changed anything. Off the event loop when called on it."""
    changed = changes(before, after)
    if not changed:
        return
    who = ac.now()
    actor = who.actor if who is not None else None
    via = who.via if who is not None else ac.SYSTEM
    for start in range(0, len(changed), _PER_ROW):
        detail: Dict[str, Any] = {"changes": changed[start:start + _PER_ROW], "store": store}
        if who is not None and who.request_id:
            detail["request"] = who.request_id
        if who is not None and who.ip:
            detail["ip"] = who.ip
        ac.off_loop(_write, actor, via, detail)


def _write(actor: Any, via: str, detail: Dict[str, Any]) -> None:
    from src.events import record_admin_audit
    record_admin_audit("settings_change", actor=actor, via=via, detail=detail)
