# SPDX-License-Identifier: AGPL-3.0-or-later
"""The repo map (`code-ide` P6, `B2326`): the project's most-used definitions,
ranked across its files, given to the agent each turn beside the project's
rules, so it knows where the important names live before it reads anything.

Aider's idea, done in the person's workstation: `code_repomap_worker.py` runs
there as the person (`python3 -I -`, standard library only), scans each source
file for its definitions and the names it uses (cached by size and time, so a
turn rescans only what changed), ranks the files with PageRank leaning towards
the ones this chat has read or written, and writes the best definitions out
until the budget is spent.

The map is project text, so it reaches the model as untrusted reference data
(`prompt_security.untrusted_context_message`), without arming the tool gate:
the person opened the project, and a gate armed on every turn of every project
would ask for a click on each one (`B1324`).

A turn waits at most `WAIT_S` for the map. A first scan of a large project
takes longer; it carries on, and the map is there from the next turn.
"""
from __future__ import annotations

import asyncio
import json
import logging
import posixpath
import time
from collections import OrderedDict
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

WORKER = Path(__file__).with_name("code_repomap_worker.py")
#: Characters of map per turn: about a thousand tokens, twice that before the
#: chat has touched a file (nothing to lean towards yet, so a wider view).
BUDGET = 4000
BUDGET_COLD = 8000
#: How long a turn waits; how long the worker may run; how long a map is reused.
WAIT_S = 5.0
RUN_S = 120
FRESH_S = 60.0
_FOCUS_PER_CHAT = 12
_CHATS = 200
_MAPS = 100

_focus: "OrderedDict[Tuple, List[str]]" = OrderedDict()
_maps: "OrderedDict[Tuple, Tuple[float, Dict[str, Any]]]" = OrderedDict()
_running: Dict[Tuple, "asyncio.Task"] = {}


def note(chat: Optional[Tuple], path: str, *, wrote: bool = False) -> None:
    """The agent read or wrote `path` in this chat: the map leans towards it
    from the next turn; a write also makes the project's map stale."""
    if chat is None or not path:
        return
    seen = _focus.setdefault(chat, [])
    _focus.move_to_end(chat)
    if path in seen:
        seen.remove(path)
    seen.append(path)
    del seen[:-_FOCUS_PER_CHAT]
    while len(_focus) > _CHATS:
        _focus.popitem(last=False)
    if wrote:
        for key in [k for k in _maps if k[0] == chat[1] and _within(path, k[1])]:
            _maps.pop(key, None)


def focus_of(chat: Optional[Tuple], root: str) -> List[str]:
    """The chat's recent files inside `root`, relative to it, newest last."""
    out = []
    for p in _focus.get(chat, []) if chat is not None else []:
        if _within(p, root):
            out.append(posixpath.relpath(p, root))
    return out


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


async def _run(client, account: str, root: str, focus: List[str], budget: int) -> Dict[str, Any]:
    got = await client.exec(account, "exec python3 -I -", cwd=root, timeout_s=RUN_S,
                            env={"PANTHEON_REPOMAP": json.dumps({"root": root, "focus": focus,
                                                                 "budget": budget})},
                            stdin=WORKER.read_text(encoding="utf-8"))
    if got.get("exit_code") != 0:
        raise RuntimeError((got.get("stderr") or "").strip()[-300:] or f"exit {got.get('exit_code')}")
    lines = [ln for ln in (got.get("stdout") or "").splitlines() if ln.strip()]
    return json.loads(lines[-1]) if lines else {}


async def build(client, account: str, root: str, *, focus: List[str],
                wait_s: float = WAIT_S) -> Optional[Dict[str, Any]]:
    """The map for `root` leaning towards `focus`, or None when it is not
    ready within `wait_s` (it goes on, and is reused for `FRESH_S`)."""
    key = (account, root, tuple(focus))
    hit = _maps.get(key)
    if hit and time.monotonic() - hit[0] < FRESH_S:
        _maps.move_to_end(key)
        return hit[1]
    task = _running.get(key)
    if task is None or task.done():
        budget = BUDGET if focus else BUDGET_COLD

        async def run() -> Dict[str, Any]:
            try:
                got = await _run(client, account, root, list(focus), budget)
                _maps[key] = (time.monotonic(), got)
                while len(_maps) > _MAPS:
                    _maps.popitem(last=False)
                return got
            finally:
                _running.pop(key, None)

        task = asyncio.ensure_future(run())
        _running[key] = task
    try:
        return await asyncio.wait_for(asyncio.shield(task), wait_s)
    except asyncio.TimeoutError:
        logger.info("repo map for %s not ready within %.0fs; the next turn has it", root, wait_s)
        return None


def render(got: Optional[Dict[str, Any]]) -> str:
    text = ((got or {}).get("text") or "").strip()
    if not text:
        return ""
    return ("The project's most-used definitions, ranked across its "
            f"{got.get('files', 0)} source files (path, then line│ definition). It is a map, not the "
            "files: read a file before changing it, and use the `lsp` tool for exact uses.\n\n" + text)


async def context_message(owner: Optional[str], session_id: Optional[str],
                          workspace: Optional[str]) -> Optional[Dict]:
    """The turn's repo map block, or None: no workspace, no workstation, no
    source files, not ready yet, or anything failing (a map never stops a turn)."""
    if not workspace:
        return None
    try:
        from src.agent_tools import subprocess_tools as sp
        from src.agent_tools.workstation_tools import _routes_tools
        from src.prompt_security import untrusted_context_message

        if not _routes_tools(owner):
            return None
        from src.workstation_access import sync_config, workstation_for
        client, account = workstation_for(owner)
        await sync_config(client)
        chat = sp.chat_key("workstation", account, session_id)
        root = workspace.rstrip("/") or "/"
        got = await build(client, account, root, focus=focus_of(chat, root))
        text = render(got)
        if not text:
            return None
        return untrusted_context_message("the project's repo map", text, arm_tool_gate=False)
    except Exception as e:  # noqa: BLE001 — a map informs a turn; it never stops one
        logger.warning("repo map not built for this turn: %s", type(e).__name__)
        return None
