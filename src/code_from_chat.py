# SPDX-License-Identifier: AGPL-3.0-or-later
"""Which project a chat reply belongs to, and the name a code block from it is
saved under there (`POST /api/code/from-chat`, `routes/code_routes.py`).

A chat's project is the workstation folder the turn ran in, as the chat route
vetted it then (`_resolve_posted_workspace`), stamped on the person's message
that started the turn under `PROJECT_KEY`. Not the workspace pill as it stands
when the button is pressed — that is one setting for the whole browser and may
point at another project by then — and never a project the page names: the
server reads the reply's own turn, so a block cannot cross into another
project. A turn that ran in no workstation folder has no project, and its
blocks have nowhere of their own to go.
"""
from __future__ import annotations

import posixpath
import re
from typing import Any, Iterable, Optional

#: The person's message's metadata key for the workstation project its turn ran in.
PROJECT_KEY = "workstation_project"

#: What a block is called when the fence named no usable file.
DEFAULT_NAME = "snippet.txt"

#: One folder or file name: no dotfiles (`.git`, `.env`, `.ssh`), nothing odd.
_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.\-]{0,99}$")
_MAX_DEPTH = 6


def _meta(message: Any) -> dict:
    meta = getattr(message, "metadata", None)
    if meta is None and isinstance(message, dict):
        meta = message.get("metadata")
    return meta if isinstance(meta, dict) else {}


def _role(message: Any) -> str:
    role = getattr(message, "role", None)
    if role is None and isinstance(message, dict):
        role = message.get("role")
    return str(role or "")


def reply_project(history: Iterable[Any], message_id: Any) -> Optional[str]:
    """The project the reply `message_id` was written in, or None when its turn
    had none. `LookupError` when `message_id` is not a reply in `history`.

    A turn's rounds and tool results all sit after the person's message that
    started it, so the reply's project is the one on the nearest person's
    message before it."""
    want = str(message_id or "")
    items = list(history or ())
    at = next((i for i, m in enumerate(items)
               if want and str(_meta(m).get("_db_id") or "") == want), None)
    if at is None or _role(items[at]) != "assistant":
        raise LookupError(want)
    for m in reversed(items[:at]):
        if _role(m) == "user":
            project = _meta(m).get(PROJECT_KEY)
            return project if isinstance(project, str) and project.startswith("/") else None
    return None


def snippet_path(asked: Any) -> str:
    """The path inside the project a block is saved at, from the file name its
    fence gave. A path that climbs out keeps only its last name; a name that
    is a dotfile or odd falls back to `DEFAULT_NAME`."""
    text = str(asked or "").strip().replace("\\", "/")
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if ".." in parts or text.startswith("/") or len(parts) > _MAX_DEPTH:
        parts = parts[-1:]
    if parts and all(_SEGMENT.match(p) for p in parts):
        return posixpath.join(*parts)
    last = parts[-1:] if parts else []
    if last and _SEGMENT.match(last[0]):
        return last[0]
    return DEFAULT_NAME


def numbered(rel: str, n: int) -> str:
    """`rel` for the `n`th try: `app.py`, then `app-2.py`, `app-3.py`."""
    if n <= 1:
        return rel
    folder, name = posixpath.split(rel)
    stem, dot, ext = name.rpartition(".")
    if not dot or not stem:
        stem, ext = name, ""
    out = f"{stem}-{n}" + (f".{ext}" if ext else "")
    return posixpath.join(folder, out) if folder else out
