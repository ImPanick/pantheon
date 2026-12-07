# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every project starts with a place for agents to write down what they know
(`code-ide` P27, `B2444`).

When a project opens in the Code window it gets two files at its top, made
only where they are missing:

  * `AGENTS.md`: the project's rules for agents (`src/code_rules.py` reads it
    every turn), starting with the rule to read `notes.md` first and keep it
    current;
  * `notes.md`: the agents' own working notes — vision and intent, design,
    where the work stands, and a handoff for the next agent — so a new agent
    learns the project from one short file instead of reading all of it.

Both names go into the project's `.gitignore`, one line each, when a line
naming them isn't there already: they are the person's and their agents'
notes, and stay on their machine unless they choose to commit them. A file
already there is never changed, and nothing already in `.gitignore` is
touched or reordered. A folder whose rules live in `CLAUDE.md` gets no
`AGENTS.md`, since `AGENTS.md` would take its place (`code_rules.RULE_FILES`);
it still gets `notes.md`, and every turn's rules block tells the agent about
it (`code_rules.render`).
"""
from __future__ import annotations

import logging
import posixpath
from typing import Dict, List, Optional

logger = logging.getLogger(__name__)

#: The two files, at the project's top.
AGENTS_FILE = "AGENTS.md"
NOTES_FILE = "notes.md"
GITIGNORE = ".gitignore"
#: A folder with this and no AGENTS.md keeps its rules there.
CLAUDE_FILE = "CLAUDE.md"

AGENTS_TEMPLATE = """# AGENTS.md

Rules for any AI agent working in this project. Read this file and notes.md before anything else, and keep notes.md current.

## Read first

notes.md holds what the last agent knew: what this project is for, how it is put together, where the work stands and what comes next. Start there instead of reading the whole codebase, then open only the files the task needs.

## Keep notes as you work

Before you end a turn that changed the project, update notes.md:

- Handoff: what you did, what is unfinished, and the next step, written for the agent who comes after you.
- Vision and intent: what the project is meant to become, in the person's words where you have them.
- Design: how it is put together and the decisions behind it, with the reason for each.
- Current state: what works, what is broken, what is in progress.

Keep it short and true. Replace what is no longer true rather than adding to the end, so the file stays quick to read.

## This project's rules

Add this project's own conventions here: how to build, test and run it, its code style, and anything an agent must never do.

AGENTS.md and notes.md are listed in .gitignore, so they stay on this machine unless you choose to commit them.
"""

NOTES_TEMPLATE = """# notes.md

Working notes for this project, kept by the agents that work in it (see AGENTS.md). Read this first, and update it before you stop.

## Vision and intent

Not written yet: what this project is for and what it should become.

## Design

Not written yet: how it is put together, and the decisions behind it.

## Current state

Not written yet: what works, what is broken, what is in progress.

## Handoff

Not written yet: what the last session did, what is unfinished, and the next step.
"""


class NotesError(Exception):
    pass


def ignore_lines_missing(gitignore: str, names: List[str]) -> List[str]:
    """The names no line of `gitignore` already covers: the name itself, with
    or without a leading `/`, the same with `**/` before it, or a blank-free
    line equal to it. A negation (`!notes.md`) counts as covering it, since
    the person chose to keep that file in git."""
    have = set()
    for raw in gitignore.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        neg = line.startswith("!")
        core = line[1:] if neg else line
        core = core.lstrip("/")
        if core.startswith("**/"):
            core = core[3:]
        have.add(core)
    return [n for n in names if n not in have]


def with_ignores(gitignore: Optional[str], names: List[str]) -> Optional[str]:
    """`.gitignore`'s new text with a line for each name it lacks, after what
    is there; None when nothing needs adding."""
    text = gitignore or ""
    missing = ignore_lines_missing(text, names)
    if not missing:
        return None
    lead = "" if not text or text.endswith("\n") else "\n"
    head = "" if not text else "\n"
    block = "# Agents' rules and working notes (Pantheon Code)\n" + "".join(f"{n}\n" for n in missing)
    return text + lead + head + block


async def _read(client, account: str, path: str) -> Optional[str]:
    from src.workstation_client import WorkstationError
    try:
        got = await client.read(account, path, max_bytes=256_000)
    except WorkstationError as e:
        if e.code == "not_found":
            return None
        raise
    return bytes(got["data"]).decode("utf-8", "replace")


async def _exists(client, account: str, path: str) -> bool:
    from src.workstation_client import WorkstationError
    try:
        await client.read(account, path, max_bytes=1)
    except WorkstationError as e:
        if e.code == "not_found":
            return False
        raise
    return True


async def scaffold(client, account: str, root: str) -> Dict[str, List[str]]:
    """Make the project's `AGENTS.md` and `notes.md` where missing and list
    both in its `.gitignore`. `{"made": [...], "ignored": [...]}` names what
    changed; an empty pair when the project had them all."""
    if not isinstance(root, str) or not root.startswith("/"):
        raise NotesError("A project is a folder written from /.")
    made: List[str] = []
    agents = posixpath.join(root, AGENTS_FILE)
    if not await _exists(client, account, agents):
        if not await _exists(client, account, posixpath.join(root, CLAUDE_FILE)):
            await client.write(account, agents, AGENTS_TEMPLATE.encode("utf-8"), make_dirs=False)
            made.append(AGENTS_FILE)
    notes = posixpath.join(root, NOTES_FILE)
    if not await _exists(client, account, notes):
        await client.write(account, notes, NOTES_TEMPLATE.encode("utf-8"), make_dirs=False)
        made.append(NOTES_FILE)
    ignore_path = posixpath.join(root, GITIGNORE)
    current = await _read(client, account, ignore_path)
    names = [AGENTS_FILE, NOTES_FILE]
    new = with_ignores(current, names)
    ignored: List[str] = []
    if new is not None:
        ignored = ignore_lines_missing(current or "", names)
        await client.write(account, ignore_path, new.encode("utf-8"), make_dirs=False)
    if made or ignored:
        logger.info("project notes: made %s, ignored %s", made, ignored)
    return {"made": made, "ignored": ignored}


__all__ = [
    "AGENTS_FILE", "NOTES_FILE", "GITIGNORE", "CLAUDE_FILE", "AGENTS_TEMPLATE",
    "NOTES_TEMPLATE", "NotesError", "ignore_lines_missing", "with_ignores", "scaffold",
]
