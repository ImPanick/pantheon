# SPDX-License-Identifier: AGPL-3.0-or-later
"""Terminals come back after a workstation restart (`code-ide` P37, `B2575`).

A terminal's output lives in a ring in the workstation (`proc_read`), so a
reload of the page or a restart of Pantheon reattaches to the same shell and
replays it. A restart of the workstation ends every shell and empties the
ring. So Pantheon keeps, for each Code-page terminal, its title, its folder and
the last `TAIL_BYTES` it printed, sealed with the instance key in its own data
folder, one file per terminal. When the Code page next lists terminals and the
workstation is a new run (its daemon's `run` changed), each kept terminal it no
longer has comes back as a new shell in the same folder, under the same title,
with what it printed before shown above a line that says the workstation
restarted. Closing a tab lets its copy go.

Only what the page read is kept (the tail follows `proc_read` by offset, so a
second reader or a replay after a reload adds nothing twice). Terminal output
can hold anything a person printed, which is why it is sealed and why the
copies are the account's alone.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: The most of a terminal's output kept, its last bytes.
TAIL_BYTES = 64 * 1024
#: How long after output the copy is written.
WRITE_DELAY_S = 2.0
#: A copy older than this is let go.
KEEP_DAYS = 7
#: The most terminals kept per account; the oldest go first.
PER_ACCOUNT_MAX = 16
#: The folder under the data folder that holds the copies.
FOLDER = "code_term_keep"

_VERSION = 1
_folder_for_tests: Optional[str] = None
#: (account, id) -> the copy in memory while output comes in.
_live: Dict[Tuple[str, str], Dict[str, Any]] = {}
_writes: "set[asyncio.Task]" = set()


def folder() -> str:
    if _folder_for_tests is not None:
        return _folder_for_tests
    from src.system_paths import data_dir
    return os.path.join(data_dir(), FOLDER)


def key_for(account: str, pid: str) -> str:
    return hashlib.sha256(f"{account}\0{pid}".encode("utf-8")).hexdigest()[:40]


def _file(key: str) -> str:
    return os.path.join(folder(), key + ".json")


def store_files() -> List[str]:
    """Every copy, for a key rotation to re-seal."""
    d = folder()
    try:
        names = os.listdir(d)
    except OSError:
        return []
    return [os.path.join(d, n) for n in sorted(names) if n.endswith(".json")]


def _seal(data: bytes) -> str:
    from src.secret_storage import encrypt
    return encrypt("t" + base64.b64encode(data).decode("ascii"))


def _unseal(sealed: Any) -> Optional[bytes]:
    from src.secret_storage import decrypt, is_encrypted
    if not isinstance(sealed, str) or not is_encrypted(sealed):
        return None
    opened = decrypt(sealed)
    if not opened.startswith("t"):
        return None   # no key opens it
    try:
        return base64.b64decode(opened[1:], validate=True)
    except ValueError:
        return None


def _read(fp: str) -> Optional[Dict[str, Any]]:
    try:
        with open(fp, encoding="utf-8") as fh:
            body = json.load(fh)
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        logger.warning("terminal copy %s unreadable: %s", os.path.basename(fp), type(e).__name__)
        return None
    return body if isinstance(body, dict) and body.get("v") == _VERSION else None


def _write(copy: Dict[str, Any]) -> bool:
    from core.atomic_io import atomic_write_json
    body = {"v": _VERSION, "account": copy["account"], "id": copy["id"], "run": copy["run"],
            "title": copy["title"], "cwd": copy["cwd"], "at": copy["at"], "upto": copy["upto"],
            "tail": _seal(bytes(copy["tail"]))}
    fp = _file(key_for(copy["account"], copy["id"]))
    try:
        os.makedirs(folder(), mode=0o700, exist_ok=True)
        atomic_write_json(fp, body)
        os.chmod(fp, 0o600)
    except OSError as e:
        logger.warning("terminal %s not kept: %s", copy["id"], type(e).__name__)
        return False
    return True


def _drop_file(key: str) -> None:
    try:
        os.unlink(_file(key))
    except FileNotFoundError:
        pass   # already gone: nothing kept, which is what closing asks for
    except OSError as e:
        logger.warning("terminal copy %s not removed: %s", key, type(e).__name__)


def _load(account: str, pid: str) -> Optional[Dict[str, Any]]:
    """The copy of `pid`, from memory or from its file."""
    got = _live.get((account, pid))
    if got is not None:
        return got
    body = _read(_file(key_for(account, pid)))
    if body is None or body.get("account") != account or body.get("id") != pid:
        return None
    tail = _unseal(body.get("tail"))
    got = {"account": account, "id": pid, "run": str(body.get("run") or ""),
           "title": str(body.get("title") or "Terminal"), "cwd": str(body.get("cwd") or ""),
           "at": float(body.get("at") or 0), "upto": int(body.get("upto") or 0),
           "tail": bytearray(tail or b""), "task": None}
    _live[(account, pid)] = got
    return got


def opened(account: str, run: Optional[str], proc: Dict[str, Any]) -> None:
    """A terminal the Code page started (or found running): keep it from now on."""
    pid = str(proc.get("id") or "")
    if not pid or not run or proc.get("kind", "pty") != "pty":
        return
    if _load(account, pid) is not None:
        return
    copy = {"account": account, "id": pid, "run": run, "title": str(proc.get("title") or "Terminal"),
            "cwd": str(proc.get("cwd") or ""), "at": time.time(), "upto": 0, "tail": bytearray(),
            "task": None}
    _live[(account, pid)] = copy
    _write(copy)
    _trim(account)


def seen(account: str, run: Optional[str], procs: Iterable[Dict[str, Any]]) -> None:
    """The terminals the workstation lists: any not kept yet (one opened
    before this, or by an agent's `run_in_terminal`) is kept from now on."""
    for p in procs:
        if isinstance(p, dict) and p.get("kind") == "pty" and p.get("running") is not False:
            opened(account, run, p)


def output(account: str, pid: str, got: Dict[str, Any]) -> None:
    """What `proc_read` answered: the part past what is kept goes on the tail."""
    copy = _live.get((account, pid))
    if copy is None:
        if not os.path.exists(_file(key_for(account, pid))):
            return
        copy = _load(account, pid)
        if copy is None:
            return
    try:
        data = base64.b64decode(str(got.get("data_b64") or ""))
        start, nxt = int(got.get("offset", 0)), int(got.get("next", 0))
    except (TypeError, ValueError):
        return
    if nxt <= copy["upto"] or not data:
        return
    copy["tail"] += data[max(0, copy["upto"] - start):]
    if len(copy["tail"]) > TAIL_BYTES:
        del copy["tail"][: len(copy["tail"]) - TAIL_BYTES]
    copy["upto"], copy["at"] = nxt, time.time()
    _write_soon(copy)


def _write_soon(copy: Dict[str, Any]) -> None:
    if copy.get("task") is not None and not copy["task"].done():
        return
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        _write(copy)
        return

    async def go():
        await asyncio.sleep(WRITE_DELAY_S)
        if _live.get((copy["account"], copy["id"])) is copy:
            await asyncio.to_thread(_write, copy)

    copy["task"] = t = loop.create_task(go())
    _writes.add(t)
    t.add_done_callback(_writes.discard)


def closed(account: str, pid: str) -> None:
    """The tab was closed: nothing to bring back."""
    copy = _live.pop((account, pid), None)
    if copy is not None and copy.get("task") is not None:
        copy["task"].cancel()
    _drop_file(key_for(account, pid))


def _mine(account: str) -> List[Dict[str, Any]]:
    out = []
    for fp in store_files():
        body = _read(fp)
        if body is None or body.get("account") != account or not body.get("id"):
            continue
        out.append(body)
    return out


def _trim(account: str) -> None:
    rows = sorted(_mine(account), key=lambda b: float(b.get("at") or 0), reverse=True)
    for b in rows[PER_ACCOUNT_MAX:]:
        closed(account, str(b["id"]))


def revivable(account: str, run: Optional[str], live_ids: Iterable[str]) -> List[Dict[str, Any]]:
    """The terminals a restart of the workstation ended, to open again:
    `{key, title, cwd, at, tail_b64}` each, newest first. Nothing while the
    workstation's run is unknown."""
    if not run:
        return []
    live = set(live_ids)
    out = []
    for body in _mine(account):
        pid = str(body["id"])
        if str(body.get("run") or "") == run or pid in live:
            continue
        if time.time() - float(body.get("at") or 0) > KEEP_DAYS * 86400:
            closed(account, pid)
            continue
        copy = _load(account, pid)
        if copy is None:
            continue
        out.append({"key": key_for(account, pid), "title": copy["title"], "cwd": copy["cwd"],
                    "at": copy["at"], "tail_b64": base64.b64encode(bytes(copy["tail"])).decode()})
    out.sort(key=lambda r: r["at"], reverse=True)
    return out


def take(account: str, key: str) -> Optional[Dict[str, Any]]:
    """The kept terminal `key` names, let go as it comes back: `{title, cwd}`,
    or None when it isn't this account's."""
    if not isinstance(key, str) or len(key) != 40 or any(c not in "0123456789abcdef" for c in key):
        return None
    body = _read(_file(key))
    if body is None or body.get("account") != account or not body.get("id"):
        return None
    pid = str(body["id"])
    if key_for(account, pid) != key:
        return None
    closed(account, pid)
    return {"title": str(body.get("title") or "Terminal"), "cwd": str(body.get("cwd") or "")}


def _reset_for_tests(path: Optional[str] = None) -> None:
    """Keep copies in `path` (a fresh temporary folder when None)."""
    global _folder_for_tests
    import tempfile
    for c in _live.values():
        if c.get("task") is not None:
            c["task"].cancel()
    _live.clear()
    _folder_for_tests = path or tempfile.mkdtemp(prefix="pantheon-term-keep-")
