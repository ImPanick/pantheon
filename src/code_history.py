# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each file's local timeline, separate from git (`code-ide` P37, `B2574`).

Every time a file is written from the Code page (a Save, an autosave, the last
person closing it, the non-live save) and every time an agent's tool writes a
file someone has open, the file as it now is goes into its timeline. The first
time, the file as it was before is put in first, so the oldest version is
always there to go back to. The Code page lists the timeline, shows any version
against the file now, and puts one back in the editor as an ordinary edit
(unsaved, and undone with Ctrl+Z), so nothing is overwritten behind the
person's back.

**Where.** In the person's workstation, as the person, under
`~/.local/share/pantheon/history/<id>/`, one folder per file (`<id>` is a hash
of its path), one file per version named `<ms>-<kind>-<sha12>[-<who>].txt`:
when, what wrote it (`before`, `save`, `auto`, `agent`), the first 12 hex of
its SHA-256 and, for an agent, which. git never sees it (the person's `.git`
is never touched), it costs nothing in a project with no git, and it goes
where the workstation's files go.

**How much.** A version the same as the newest is not kept again. Autosaves
within `AUTO_EVERY_S` of each other are one version, the newest, so typing
with autosave on doesn't fill the timeline. At most `MAX_VERSIONS` per file;
the oldest go first. A file over `MAX_BYTES` has no timeline.
"""
from __future__ import annotations

import hashlib
import posixpath
import re
import shlex
import time
from typing import Any, Dict, List, Optional

from src.workstation_client import WorkstationError

#: Where the timelines live, under the account's home.
HISTORY_DIR = ".local/share/pantheon/history"
#: The most versions kept for one file.
MAX_VERSIONS = 100
#: A file bigger than this has no timeline.
MAX_BYTES = 2_000_000
#: Autosaves closer together than this are one version.
AUTO_EVERY_S = 300
#: What may have written a version.
KINDS = ("before", "save", "auto", "agent")

_NAME = re.compile(r"^(\d{13})-(before|save|auto|agent)-([0-9a-f]{12})(?:-([a-z0-9_-]{1,40}))?\.txt$")


class HistoryError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


def folder_for(home: str, path: str) -> str:
    key = hashlib.sha256(path.encode("utf-8")).hexdigest()[:32]
    return posixpath.join(home, HISTORY_DIR, key)


def _sha12(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:12]


def _who(raw: str) -> str:
    return re.sub(r"[^a-z0-9_-]+", "-", (raw or "").lower()).strip("-")[:40]


def parse(name: str) -> Optional[Dict[str, Any]]:
    m = _NAME.match(name)
    if not m:
        return None
    return {"id": name, "at": int(m.group(1)) / 1000.0, "kind": m.group(2), "sha": m.group(3),
            "who": m.group(4) or ""}


async def _versions(client, account: str, folder: str) -> List[Dict[str, Any]]:
    """This file's versions, oldest first."""
    try:
        got = await client.list(account, folder)
    except WorkstationError as e:
        if e.code == "not_found":
            return []
        raise
    out = []
    for ent in got.get("entries") or []:
        if ent.get("type") not in (None, "file"):
            continue
        v = parse(posixpath.basename(str(ent.get("path") or "")))
        if v is not None:
            out.append(v)
    out.sort(key=lambda v: v["id"])
    return out


async def _rm(client, account: str, folder: str, names: List[str]) -> None:
    if not names:
        return
    q = shlex.quote
    await client.exec(account, "rm -f -- " + " ".join(q(posixpath.join(folder, n)) for n in names),
                      timeout_s=30)


async def record(client, account: str, home: str, path: str, data: bytes, *, kind: str,
                 who: str = "", before: Optional[bytes] = None,
                 now: Optional[float] = None) -> Optional[str]:
    """Put `data` (the file's bytes as written) in `path`'s timeline; with
    `before`, the file as it was is put in first when the timeline is empty.
    The new version's id, or None when nothing new was kept."""
    if kind not in KINDS:
        raise ValueError(kind)
    if len(data) > MAX_BYTES:
        return None
    folder = folder_for(home, path)
    have = await _versions(client, account, folder)
    ms = int((now if now is not None else time.time()) * 1000)
    if not have and before is not None and len(before) <= MAX_BYTES and before != data:
        name = f"{ms - 1:013d}-before-{_sha12(before)}.txt"
        await client.write(account, posixpath.join(folder, name), before, make_dirs=True)
        await client.write(account, posixpath.join(folder, "path"), path.encode("utf-8"))
        have.append(parse(name))
    sha = _sha12(data)
    drop: List[str] = []
    if have:
        last = have[-1]
        if last["sha"] == sha:
            return None   # nothing new since the newest version
        if kind == "auto" and last["kind"] == "auto" and ms / 1000.0 - last["at"] < AUTO_EVERY_S:
            drop.append(last["id"])   # one autosave burst is one version: its newest
            have.pop()
    tag = _who(who)
    name = f"{ms:013d}-{kind}-{sha}" + (f"-{tag}" if tag else "") + ".txt"
    await client.write(account, posixpath.join(folder, name), data, make_dirs=True)
    if not have:
        await client.write(account, posixpath.join(folder, "path"), path.encode("utf-8"))
    have.append(parse(name))
    if len(have) > MAX_VERSIONS:
        drop += [v["id"] for v in have[: len(have) - MAX_VERSIONS]]
    await _rm(client, account, folder, drop)
    return name


async def timeline(client, account: str, home: str, path: str) -> List[Dict[str, Any]]:
    """`path`'s versions, newest first."""
    return list(reversed(await _versions(client, account, folder_for(home, path))))


async def version(client, account: str, home: str, path: str, vid: str) -> bytes:
    """One version's bytes."""
    if not isinstance(vid, str) or parse(vid) is None:
        raise HistoryError(400, "“id” names a version from the file's timeline.")
    try:
        got = await client.read(account, posixpath.join(folder_for(home, path), vid),
                                max_bytes=MAX_BYTES + 1)
    except WorkstationError as e:
        if e.code == "not_found":
            raise HistoryError(404, "That version is no longer in the file's timeline.")
        raise
    return bytes(got["data"])
