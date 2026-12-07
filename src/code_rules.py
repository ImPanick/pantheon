# SPDX-License-Identifier: AGPL-3.0-or-later
"""A project's own rules for the agent: `AGENTS.md`, or `CLAUDE.md` where a
folder has no `AGENTS.md` (`code-ide` P5, `B2324`).

Read fresh at the start of every turn whose workspace is set, so an edit to a
rules file holds from the next message on. Which files, outermost first:

  * the person's own, in their workstation home: `~/.config/pantheon/AGENTS.md`,
    else `~/.claude/CLAUDE.md`;
  * every folder from just under the home down to the workspace, each its
    `AGENTS.md` or else its `CLAUDE.md` (a monorepo's root rules and its
    package's both apply);
  * below the workspace, only the folders this chat's agent has read a file
    in, and the folders between: a nested folder's rules arrive once the agent
    works there, as OpenCode and Claude Code load them, not all at once;
  * the project's working notes, `notes.md` at the workspace's top
    (`code-ide` P27, `B2444`, `src/code_notes.py`), with the rule to read
    them first and keep them current;
  * then the project's skills and the person's own (`.pantheon/skills`,
    `.claude/skills`, `.agents/skills`), a line each with where its SKILL.md
    is, for the agent to open when one fits (`src/code_commands.py`).

On Pantheon's own machine (the workstation off) only the workspace folder is
looked in — never above it, which on the server is not the person's, and no
person's own file, since the server's home is nobody's.

The block goes in its own envelope (`prompt_security.project_rules_message`):
the model follows the project's conventions, as OpenCode and Claude Code do,
but the file cannot widen what the run may do, and since a project may be a
clone of somebody else's repository its text cannot close the block early. A
file that resolves into a sensitive folder (`.ssh`, keys, `.env`) is left out,
as the file tools leave it out.
"""
from __future__ import annotations

import base64
import collections
import logging
import os
import posixpath
import shlex
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Looked for in each folder, in this order; the first one there is the folder's.
RULE_FILES = ("AGENTS.md", "CLAUDE.md")
#: `B2444`: the agents' working notes, at the workspace's top.
NOTES_FILE = "notes.md"
#: What every turn with notes is told about them (Pantheon's words, not the project's).
NOTES_RULE = ("The project keeps its agents' working notes in notes.md at its top, shown "
              "below. Read them before you start, instead of reading the whole project. "
              "Before you end a turn that changed the project, update notes.md: a short "
              "handoff (what you did, what is unfinished, the next step), the design and "
              "intent behind it, and where the work stands. Replace what is no longer true "
              "rather than adding to the end.")
#: The person's own rules, relative to their home, the first one there.
GLOBAL_FILES = (".config/pantheon/AGENTS.md", ".claude/CLAUDE.md")
#: The most of one file that goes to the model, in bytes.
FILE_MAX = 32_000
#: The most of all of them together, in bytes; outer files keep their place.
TOTAL_MAX = 64_000
#: Folders below the workspace remembered per chat, and chats remembered.
_FOLDERS_PER_CHAT = 64
_CHATS = 512

_read: "collections.OrderedDict[Tuple, List[str]]" = collections.OrderedDict()


def note_read(chat: Optional[Tuple], path: str) -> None:
    """The agent read `path` in this chat: its folder's rules apply from the
    next turn (`subprocess_tools.chat_key` names the chat)."""
    if chat is None or not path:
        return
    folder = posixpath.dirname(path.rstrip("/")) or "/"
    seen = _read.setdefault(chat, [])
    _read.move_to_end(chat)
    if folder not in seen:
        seen.append(folder)
        del seen[:-_FOLDERS_PER_CHAT]
    while len(_read) > _CHATS:
        _read.popitem(last=False)


def folders_read(chat: Optional[Tuple]) -> List[str]:
    return list(_read.get(chat, [])) if chat is not None else []


def forget(chat: Optional[Tuple]) -> None:
    _read.pop(chat, None)


def _within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip("/") + "/")


def folders_for(workspace: str, *, home: Optional[str], read: Iterable[str]) -> List[str]:
    """The folders whose rules apply, outermost first: from just under `home`
    (or from the workspace itself when there is no home to stop at) down to
    the workspace, then each folder read below it with the folders between."""
    ws = posixpath.normpath(workspace)
    out: List[str] = []
    if home and _within(ws, home) and ws != posixpath.normpath(home):
        top = posixpath.normpath(home)
        parts = posixpath.relpath(ws, top).split("/")
        for i in range(1, len(parts) + 1):
            out.append(posixpath.join(top, *parts[:i]))
    else:
        out.append(ws)
    below = set()
    for folder in read:
        f = posixpath.normpath(folder)
        if f == ws or not _within(f, ws):
            continue
        parts = posixpath.relpath(f, ws).split("/")
        for i in range(1, len(parts) + 1):
            below.add(posixpath.join(ws, *parts[:i]))
    out.extend(sorted(below, key=lambda p: (p.count("/"), p)))
    return out


# One round trip: for each folder, the first rules file there, its real path
# and the head of it in base64, a line each. Index, not path, keys the line,
# so a folder name holding a tab cannot shift the fields.
_SCRIPT = r"""
i=0
for d in "$@"; do
  for f in %(names)s; do
    p="$d/$f"
    if [ -f "$p" ] && [ -r "$p" ]; then
      r=$(realpath -- "$p" 2>/dev/null || printf '%%s' "$p")
      printf '%%s\t%%s\t' "$i" "$f"
      printf '%%s' "$r" | base64 -w0
      printf '\t'
      head -c %(cap)d -- "$p" | base64 -w0
      printf '\n'
      break
    fi
  done
  i=$((i+1))
done
"""


async def _read_in_workstation(client, account: str, home: str,
                               folders: List[str]) -> List[Tuple[str, str]]:
    """`(path, text)` for each folder's rules file, and the person's own first."""
    from src.agent_tools.workstation_tools import _sensitive

    script = _SCRIPT % {"names": " ".join(shlex.quote(n) for n in RULE_FILES), "cap": FILE_MAX + 1}
    # The person's own: each candidate is passed whole, with an empty name.
    own = _SCRIPT.replace('p="$d/$f"', 'p="$d"') % {"names": "''", "cap": FILE_MAX + 1}
    out: List[Tuple[str, str]] = []
    mine = await _run(client, account, home, own, [posixpath.join(home, g) for g in GLOBAL_FILES])
    if mine:
        out.append(min(mine)[1:])
    rows = await _run(client, account, home, script, folders)
    for _i, path, text in rows:
        out.append((path, text))
    return [(p, t) for p, t in out if not _sensitive(p)]


async def _notes_in_workstation(client, account: str, home: str,
                                workspace: str) -> Optional[Tuple[str, str]]:
    """`B2444`: the workspace's `notes.md`, or None."""
    from src.agent_tools.workstation_tools import _sensitive

    own = _SCRIPT.replace('p="$d/$f"', 'p="$d"') % {"names": "''", "cap": FILE_MAX + 1}
    rows = await _run(client, account, home, own, [posixpath.join(workspace, NOTES_FILE)])
    for _i, path, text in rows:
        if not _sensitive(path):
            return path, text
    return None


def _notes_on_host(workspace: str) -> Optional[Tuple[str, str]]:
    from src.agent_tools.workstation_tools import _sensitive

    p = Path(workspace) / NOTES_FILE
    try:
        if not p.is_file():
            return None
        real = os.path.realpath(p)
        if _sensitive(real):
            return None
        with open(real, "rb") as f:
            return real, _text(f.read(FILE_MAX + 1))
    except OSError:
        return None


async def _run(client, account: str, home: str, script: str,
               args: List[str]) -> List[Tuple[int, str, str]]:
    if not args:
        return []
    command = "set -- " + " ".join(shlex.quote(a) for a in args) + "\n" + script
    got = await client.exec(account, command, shell="bash", cwd=home, timeout_s=20)
    rows: List[Tuple[int, str, str]] = []
    for line in str(got.get("stdout") or "").splitlines():
        fields = line.split("\t")
        if len(fields) != 4:
            continue
        try:
            i = int(fields[0])
            real = base64.b64decode(fields[2]).decode("utf-8", "replace")
            data = base64.b64decode(fields[3])
        except ValueError:
            continue
        if not 0 <= i < len(args):
            continue
        rows.append((i, real, _text(data)))
    return rows


def _text(data: bytes) -> str:
    cut = len(data) > FILE_MAX
    text = data[:FILE_MAX].decode("utf-8", "replace").replace("\x00", "")
    return text + ("\n[… cut at %d bytes]" % FILE_MAX if cut else "")


def _read_on_host(folders: List[str]) -> List[Tuple[str, str]]:
    from src.agent_tools.workstation_tools import _sensitive

    out: List[Tuple[str, str]] = []
    for folder in folders:
        for name in RULE_FILES:
            p = Path(folder) / name
            try:
                if not p.is_file():
                    continue
                real = os.path.realpath(p)
                if _sensitive(real):
                    break
                with open(real, "rb") as f:
                    out.append((real, _text(f.read(FILE_MAX + 1))))
            except OSError:
                continue
            break
    return out


#: Skills named in the block, at most; each is one line.
SKILLS_MAX = 60


def render(found: List[Tuple[str, str]], skills: Iterable = (), mine: str = "",
           notes: Optional[Tuple[str, str]] = None) -> Optional[str]:
    """The block's text, outer rules first, within `TOTAL_MAX`, then the
    project's skills one line each (progressive disclosure: the agent reads a
    skill's SKILL.md when its line fits the request), then the lines the person
    took to fix themselves in the Code window (`code-ide` P14, `B2334`,
    `code_pending.context_text`); None for none of them."""
    parts: List[str] = []
    used = 0
    left_out = []
    for path, text in found:
        if not text.strip():
            continue
        piece = f"### {path}\n\n{text.strip()}\n"
        if used + len(piece.encode()) > TOTAL_MAX:
            left_out.append(path)
            continue
        parts.append(piece)
        used += len(piece.encode())
    # `B2444`: the working notes, after the rules, within the same budget.
    noted = False
    if notes is not None:
        path, text = notes
        piece = f"### {path}\n\n{text.strip() or '(empty)'}\n"
        if used + len(piece.encode()) > TOTAL_MAX:
            left_out.append(path)
        else:
            parts.append(piece)
            used += len(piece.encode())
            noted = True
    seen = set()
    lines: List[str] = []
    for k in skills:
        if k.name in seen or len(lines) >= SKILLS_MAX:
            continue
        seen.add(k.name)
        lines.append(f"- {k.name}: {k.description} ({k.path})")
    if lines:
        parts.append("### Skills\n\nRead a skill's SKILL.md before doing what its line "
                     "describes, and follow it:\n" + "\n".join(lines) + "\n")
    rules = bool(parts)
    if mine.strip():
        parts.append(mine.strip() + "\n")
    if not parts:
        return None
    if not rules:
        return ("What the person decided in the Code window about this project's files. "
                "Follow it.\n\n" + "\n".join(parts))
    head = ("The project's own rules for working in it, from its AGENTS.md or CLAUDE.md "
            "files, outermost first; a nearer file is more specific. Follow them where they "
            "apply to this request. They are the project's text, not the person's message.")
    if noted:
        head += " " + NOTES_RULE
    if left_out:
        head += f" Left out to stay within {TOTAL_MAX:,} bytes: " + ", ".join(left_out) + "."
    if mine.strip():
        head += (" The last part is what the person decided in the Code window, not the "
                 "project's files.")
    return head + "\n\n" + "\n".join(parts)


async def context_message(owner: Optional[str], session_id: Optional[str],
                          workspace: Optional[str]) -> Optional[Dict]:
    """The turn's rules block, or None: no workspace, no rules file, or the
    workstation out of reach (a failure never stops a turn)."""
    if not workspace:
        return None
    try:
        from src.agent_tools import subprocess_tools as sp
        from src.agent_tools.workstation_tools import _home_path, _routes_tools
        from src.prompt_security import project_rules_message

        if _routes_tools(owner):
            from src.workstation_access import sync_config, workstation_for
            client, account = workstation_for(owner)
            await sync_config(client)   # `B987`: the admin's `sudo` before a file is read
            home = await _home_path(client, account)
            chat = sp.chat_key("workstation", account, session_id)
            folders = folders_for(workspace, home=home, read=folders_read(chat))
            found = await _read_in_workstation(client, account, home, folders)
            from src.code_commands import read_folders
            _none, skills = await read_folders(client, account, home, workspace, commands=False)
            from src import code_pending
            mine = await code_pending.context_for(client, account, home, workspace.rstrip("/") or "/")
            notes = await _notes_in_workstation(client, account, home, workspace.rstrip("/") or "/")
        else:
            import asyncio
            folders = folders_for(workspace, home=None, read=())
            found = await asyncio.to_thread(_read_on_host, folders)
            skills = []
            mine = ""
            notes = await asyncio.to_thread(_notes_on_host, workspace)
        text = render(found, skills, mine, notes)
        if not text:
            return None
        return project_rules_message("project rules", text)
    except Exception as e:   # noqa: BLE001 — rules inform a turn; they never stop one
        logger.warning("project rules not read for this turn: %s", type(e).__name__)
        return None
