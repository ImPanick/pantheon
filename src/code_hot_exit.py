# SPDX-License-Identifier: AGPL-3.0-or-later
"""Hot exit: unsaved text outlives a reload and a restart (`code-ide` P37, `B2573`).

The owner, 2026-12-11, choosing robustness first: losing unsaved work is the
one failure that costs trust. A live document (`src/code_live.py`) holds what
the people typed in memory, and with autosave off that text is written to the
file only on Save. Until now a restart of Pantheon, or of the copy that keeps
the documents, lost it.

**What is kept.** While a document's text differs from its file, a copy is
kept here, in Pantheon's data folder (never in the workstation, which a
workstation restart may wipe): the text, the file's text it was typed over
(`base`), the line ending and when. It is written a moment after the typing
stops (`KEEP_DELAY_S`) and taken away as soon as the text and the file agree
again: a save, an autosave, the person choosing Don't save, or undoing back to
what the file holds.

**What comes back.** When the document is next opened from its file (after a
restart, or once everyone had left without saving), the kept text is put back
as unsaved text, so the editor shows it with its unsaved mark and the person
decides. If the file changed in the meantime (a terminal, git, another
editor), what changed in the file since `base` is merged into the kept text
three ways (`code_live.merge3`), the same merge an agent's write gets: nothing
typed is lost and the file's newer lines are in it.

**Whose.** A copy is keyed by the document's room (the workstation account, or
a shared project's `project:<id>`) and the file, exactly as the document is,
so it comes back only to whoever reaches that document; the routes decide who
that is, as they decide every Code route.

**At rest.** The text and its base are sealed with the instance key
(`src/secret_storage.py`), since unsaved code can hold anything a file can.
The folder is one of the stores a key rotation re-seals (`json_stores` in
`src/key_rotation.py`), so a rotation leaves every copy readable.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

#: How long after the last change the copy is written.
KEEP_DELAY_S = 1.0
#: The folder under the data folder that holds the copies.
FOLDER = "code_hot_exit"
#: The most copies kept per room; the oldest go first.
PER_ROOM_MAX = 200
#: A copy older than this is let go.
KEEP_DAYS = 30

_VERSION = 1
_folder_for_tests: Optional[str] = None


def folder() -> str:
    if _folder_for_tests is not None:
        return _folder_for_tests
    from src.system_paths import data_dir
    return os.path.join(data_dir(), FOLDER)


def _name(room: str, path: str) -> str:
    return hashlib.sha256(f"{room}\0{path}".encode("utf-8")).hexdigest()[:40] + ".json"


def _file(room: str, path: str) -> str:
    return os.path.join(folder(), _name(room, path))


def store_files() -> List[str]:
    """Every copy, for a key rotation to re-seal."""
    d = folder()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return [os.path.join(d, n) for n in sorted(names) if n.endswith(".json")]


def keep(room: str, path: str, *, text: str, base: str, eol: str) -> bool:
    """Keep `text`, typed over `base` (the file's text), for `room`'s `path`."""
    from core.atomic_io import atomic_write_json
    body = {"v": _VERSION, "room": room, "path": path, "eol": eol, "at": time.time(),
            "text": _seal(text), "base": _seal(base)}
    try:
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        atomic_write_json(_file(room, path), body)
        os.chmod(_file(room, path), 0o600)
    except OSError as e:
        logger.warning("hot exit: unsaved text of %s not kept: %s", path, type(e).__name__)
        return False
    _trim(room)
    return True


def drop(room: str, path: str) -> bool:
    """The text and the file agree again: nothing to keep."""
    try:
        os.unlink(_file(room, path))
        return True
    except FileNotFoundError:
        return False
    except OSError as e:
        logger.warning("hot exit: copy of %s not removed: %s", path, type(e).__name__)
        return False


def _read(fp: str) -> Optional[Dict[str, Any]]:
    try:
        with open(fp, encoding="utf-8") as fh:
            body = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning("hot exit: copy %s unreadable: %s", os.path.basename(fp), type(e).__name__)
        return None
    return body if isinstance(body, dict) and body.get("v") == _VERSION else None


def _seal(value: str) -> str:
    """`value` sealed with the instance key. A mark goes in front, so a file
    that itself starts like a sealed value is still sealed, and an empty one
    still says it is empty."""
    from src.secret_storage import encrypt
    return encrypt("t" + value)


def _unseal(sealed: Any) -> Optional[str]:
    from src.secret_storage import decrypt, is_encrypted
    if not isinstance(sealed, str) or not is_encrypted(sealed):
        return None
    opened = decrypt(sealed)
    return opened[1:] if opened.startswith("t") else None   # "" when no key opens it


def _open(body: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """The copy with its text and base unsealed; None when no key opens it."""
    out = dict(body)
    for k in ("text", "base"):
        v = _unseal(body.get(k))
        if v is None:
            return None
        out[k] = v
    return out


def recall(room: str, path: str) -> Optional[Dict[str, Any]]:
    """The copy kept for `room`'s `path`: `{text, base, eol, at}`, or None."""
    body = _read(_file(room, path))
    if body is None or body.get("room") != room or body.get("path") != path:
        return None
    if time.time() - float(body.get("at") or 0) > KEEP_DAYS * 86400:
        drop(room, path)
        return None
    return _open(body)


def kept_in(room: str, prefix: str = "") -> List[Dict[str, Any]]:
    """The files under `prefix` with unsaved text kept for `room`, newest
    first: `{path, at}` each, without their text."""
    out = []
    pre = prefix.rstrip("/") + "/" if prefix else ""
    for fp in store_files():
        body = _read(fp)
        if body is None or body.get("room") != room:
            continue
        p = body.get("path")
        if not isinstance(p, str) or (pre and not p.startswith(pre)):
            continue
        out.append({"path": p, "at": float(body.get("at") or 0)})
    out.sort(key=lambda r: r["at"], reverse=True)
    return out


def _trim(room: str) -> None:
    rows = kept_in(room)
    for r in rows[PER_ROOM_MAX:]:
        drop(room, r["path"])


def restored_text(kept: Dict[str, Any], disk: str) -> Optional[str]:
    """What the document opens with: the kept text, with whatever changed in
    the file since it was typed merged in; None when it says nothing the file
    doesn't (so there is nothing to bring back)."""
    from src import code_live as LV
    text, base = kept["text"], kept["base"]
    if text == disk:
        return None
    if base != disk:
        text = LV.apply_edits(text, LV.merge3(base, text, disk))
    return None if text == disk else text


def _reset_for_tests(path: Optional[str] = None) -> None:
    """Keep copies in `path` (a fresh temporary folder when None), so a test
    never reads or leaves one in the real data folder."""
    import tempfile
    global _folder_for_tests
    _folder_for_tests = path or tempfile.mkdtemp(prefix="pantheon-hot-exit-")
