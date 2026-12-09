# SPDX-License-Identifier: AGPL-3.0-or-later
"""Stores a migration replaced are retired, never deleted (`B2453`).

A migration that rewrites a store in place (`B2450` gives every account a
permanent id in `auth.json`; the next phase moves every owner key onto it)
first copies what it is about to change into `data/retired/<when>-<why>/`,
with a `RETIRED.txt` saying what the copy is and that nothing reads it. The
copies stay until an admin purges them (`GET /api/auth/retired`,
`DELETE /api/auth/retired/{name}`), so an upgrade can always be undone by
hand and nothing a person owned disappears because the code moved on.

The copies hold what the originals held, password hashes and second-factor
secrets included, so the folder and every file in it are owner-only (0700 and
0600) and the export never reaches them.
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import time
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

RETIRED_DIRNAME = "retired"
MARKER = "RETIRED.txt"
_NAME = re.compile(r"^[0-9]{8}T[0-9]{6}Z-[a-z0-9-]{1,64}$")


def retired_root(data_dir: str) -> str:
    return os.path.join(data_dir, RETIRED_DIRNAME)


def retire(data_dir: str, reason: str, paths: List[str], *, note: str = "") -> Optional[str]:
    """Copy *paths* into a new retired folder before a migration changes them.

    Answers the folder's name, or None when none of the paths exists. Raises
    when a copy fails, so the caller can decline to migrate: changing a store
    whose retired copy could not be written would lose the prior state."""
    present = [p for p in paths if p and os.path.isfile(p)]
    if not present:
        return None
    slug = re.sub(r"[^a-z0-9-]+", "-", reason.lower()).strip("-")[:64] or "migration"
    root = retired_root(data_dir)
    os.makedirs(root, mode=0o700, exist_ok=True)
    stamp = time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
    name = f"{stamp}-{slug}"
    target = os.path.join(root, name)
    n = 1
    while os.path.exists(target):
        n += 1
        name = f"{stamp}-{slug}-{n}"[:80]
        target = os.path.join(root, name)
    os.makedirs(target, mode=0o700)
    try:
        for path in present:
            dest = os.path.join(target, os.path.basename(path))
            shutil.copy2(path, dest)
            os.chmod(dest, 0o600)
        with open(os.path.join(target, MARKER), "w", encoding="utf-8") as fh:
            fh.write(
                "Retired by Pantheon before a migration changed these files.\n"
                f"Reason: {reason}\n"
                f"When (UTC): {time.strftime('%Y-%m-%d %H:%M:%S', time.gmtime())}\n"
                f"Files: {', '.join(os.path.basename(p) for p in present)}\n"
                + (f"{note}\n" if note else "")
                + "Nothing reads this folder. It stays until an admin purges it in\n"
                "Settings > Users > Retired copies, or with DELETE /api/auth/retired/<name>.\n"
                "To roll back by hand: stop Pantheon, copy these files back over the\n"
                "ones in data/, start it again.\n"
            )
        os.chmod(os.path.join(target, MARKER), 0o600)
    except Exception:
        shutil.rmtree(target, ignore_errors=True)
        raise
    logger.warning("Retired a copy of %s to %s before migrating (%s)",
                   ", ".join(os.path.basename(p) for p in present), target, reason)
    return name


def list_retired(data_dir: str) -> List[Dict[str, Any]]:
    root = retired_root(data_dir)
    out: List[Dict[str, Any]] = []
    if not os.path.isdir(root):
        return out
    for name in sorted(os.listdir(root)):
        folder = os.path.join(root, name)
        if not (_NAME.match(name) and os.path.isdir(folder)):
            continue
        files, size = [], 0
        for entry in sorted(os.listdir(folder)):
            p = os.path.join(folder, entry)
            if os.path.isfile(p) and entry != MARKER:
                files.append(entry)
                size += os.path.getsize(p)
        reason = ""
        try:
            with open(os.path.join(folder, MARKER), encoding="utf-8") as fh:
                for line in fh:
                    if line.startswith("Reason: "):
                        reason = line[len("Reason: "):].strip()
                        break
        except OSError:
            # A copy without its note still lists, with the reason shown blank.
            pass
        out.append({"name": name, "reason": reason, "files": files, "bytes": size})
    return out


def purge_retired(data_dir: str, name: str) -> bool:
    """Delete one retired folder for good. An admin's act, never a migration's."""
    if not _NAME.match(name or ""):
        return False
    folder = os.path.join(retired_root(data_dir), name)
    if not os.path.isdir(folder) or not os.path.isfile(os.path.join(folder, MARKER)):
        return False
    shutil.rmtree(folder)
    logger.warning("Purged retired copy %s", name)
    return True

