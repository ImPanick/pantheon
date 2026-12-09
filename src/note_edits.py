# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2490` — a save made from an old copy of a note is refused.

The note editor sends, with a save, what it saw when it opened: the note's
title, its text, and its checklist as text and tick (`noteBase` in
`static/js/noteEditor.js`). Another tab, another device or an agent may have
changed the note since. A save made over that change would quietly throw it
away, so `PUT /api/notes/{id}` asks :func:`note_base_is_current` first and
answers 409 with the newer copy; the editor keeps the person's version as
the note's draft.

Only what the editor writes over is compared. Pinning, a colour, a reminder,
the sort order and an agent's bookkeeping on an item (its run, its status)
change a note without making the person's text stale.
"""

from __future__ import annotations

import json
from typing import Any, Iterable, Mapping, Optional


def _items(raw: Any) -> list[tuple[str, bool]]:
    """A checklist as (text, ticked) pairs, from the stored JSON or a list."""
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (json.JSONDecodeError, TypeError):
            raw = None
    if not isinstance(raw, Iterable) or isinstance(raw, (str, bytes, Mapping)):
        return []
    out = []
    for it in raw:
        if not isinstance(it, Mapping):
            continue
        out.append((str(it.get("text") or ""), bool(it.get("done"))))
    return out


def note_base_is_current(title: Optional[str], content: Optional[str],
                         items: Any, base: Optional[Mapping[str, Any]]) -> bool:
    """Whether the stored note still matches ``base``, what the editor saw.

    ``title``, ``content`` and ``items`` are the stored row's (items as its
    JSON text). A key ``base`` leaves out is not compared, and no base at all
    (an older page, an agent, a one-field change) is always current.
    """
    if not isinstance(base, Mapping):
        return True
    if "title" in base and (title or "").strip() != str(base.get("title") or "").strip():
        return False
    if "content" in base and (content or "") != str(base.get("content") or ""):
        return False
    if "items" in base and _items(items) != _items(base.get("items")):
        return False
    return True
