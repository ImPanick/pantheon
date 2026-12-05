# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code chat's slash commands (`code-ide` P5, `B2324`).

A command is a Markdown file whose body is the message it sends, as in
OpenCode and Claude Code, so a project's existing command folders work as
they are. Where they come from, the first of a name winning:

  * the project: `.pantheon/commands`, `.opencode/commands` (or `command`),
    `.claude/commands`, each read in the person's workstation; a file in a
    sub-folder is `folder:name`;
  * the person's own: the same folders under `~/.config/pantheon`,
    `~/.config/opencode` and `~/.claude`;
  * the project's skills (`.pantheon/skills`, `.claude/skills`,
    `.agents/skills`, `.opencode/skills`, and the person's under their home):
    `/name` tells the agent to read that skill's SKILL.md and follow it;
  * Pantheon's own: `/init` (write or improve the project's AGENTS.md) and
    `/review` (review the uncommitted changes), which a project file of the
    same name replaces;
  * the prompts of the MCP servers this person may use: `/mcp:server:prompt`.

A body may hold `$ARGUMENTS` (everything after the name), `$1`, `$2`, … (each
argument, split as a shell splits) and `` !`command` `` (run in the project
folder in the workstation, its output put in its place). Arguments go into a
`` !`…` `` command quoted, so what the person typed after the name is never
read as more shell. Frontmatter may name an `agent` (summoned for that
message: the project's own of that name first, `src/code_agents.py`, else
one from the hall), a `model`, a `description` and an `argument-hint`.

`/undo`, `/redo` and `/btw` are the chat's own and are not files.
"""
from __future__ import annotations

import asyncio
import base64
import logging
import posixpath
import re
import shlex
import time
from dataclasses import asdict, dataclass
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: Folders read for command files, relative to the project, in order.
PROJECT_DIRS = (".pantheon/commands", ".opencode/commands", ".opencode/command", ".claude/commands")
#: The same, relative to the person's workstation home.
USER_DIRS = (".config/pantheon/commands", ".config/opencode/commands",
             ".config/opencode/command", ".claude/commands")
#: Folders read for skills (`<folder>/<name>/SKILL.md`), project then home.
PROJECT_SKILL_DIRS = (".pantheon/skills", ".claude/skills", ".agents/skills", ".opencode/skills")
USER_SKILL_DIRS = (".config/pantheon/skills", ".claude/skills", ".agents/skills")
#: The chat's own commands, which no file can be.
RESERVED = frozenset({"undo", "redo", "btw"})
#: The most of a command file read, in bytes, and the most commands listed.
FILE_MAX = 64_000
LIST_MAX = 400
#: `` !`…` `` commands in one expansion, each one's time and output limits.
SHELL_MAX = 10
SHELL_TIMEOUT_S = 30
SHELL_OUTPUT_MAX = 20_000

_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,63}$")
_ARG = re.compile(r"(?<!\\)\$(ARGUMENTS|\d+)")
_SHELL = re.compile(r"!`([^`\n]+)`")


@dataclass
class Command:
    name: str
    description: str
    body: str
    source: str                  # project | user | skill | builtin | mcp
    path: str = ""
    agent: str = ""
    model: str = ""
    argument_hint: str = ""

    def listed(self) -> Dict[str, str]:
        out = asdict(self)
        out.pop("body")
        return out


# ── Pantheon's own ──────────────────────────────────────────────────────────

_INIT = """Write or improve this project's AGENTS.md, the file of rules every agent working here reads first.

Look at the project before writing anything: its README, its build and package files, its test setup, its folder layout, any CI workflow, and any rules it already keeps for agents or editors (AGENTS.md, CLAUDE.md, .cursorrules, .cursor/rules, .github/copilot-instructions.md). If an AGENTS.md is there, improve it rather than start over, and keep what is still true.

Then write AGENTS.md in the project's top folder, short enough to read in a minute (about 150 lines at most), with:
- how to install, build, run, lint and test, as exact commands, including how to run a single test;
- the code style that is not obvious from a formatter config: naming, imports, error handling, types;
- the layout: which folder holds what, and where new code of each kind goes;
- anything a newcomer would get wrong here.

Write only what you found in the project; do not invent commands. $ARGUMENTS"""

_REVIEW = """Review the changes in this project that are not committed yet: run `git status`, `git diff` and `git diff --staged`, and read the changed files where the diff alone does not show enough.

Report, most serious first: bugs, broken edge cases, security problems, missing tests, and anything that breaks the project's own rules (AGENTS.md or CLAUDE.md). For each, give the file and line and what to change. Do not change any file. $ARGUMENTS"""

BUILTINS: Tuple[Command, ...] = (
    Command("init", "Write or improve this project's AGENTS.md", _INIT, "builtin",
            argument_hint="[what to stress]"),
    Command("review", "Review the uncommitted changes", _REVIEW, "builtin",
            argument_hint="[what to look at]"),
)


# ── reading the files ───────────────────────────────────────────────────────

# One round trip. Each argument is `c:<folder>` (command files under it, three
# folders deep) or `s:<folder>` (skills: `<folder>/<name>/SKILL.md`). A line per
# file: the argument's index, the file's path under the folder, its real path,
# and the head of it, the last three in base64.
_SCRIPT = r"""
i=0
for a in "$@"; do
  kind=${a%%%%:*}; d=${a#*:}
  if [ -d "$d" ]; then
    if [ "$kind" = s ]; then
      list=$(find "$d/" -mindepth 2 -maxdepth 2 -type f -name SKILL.md 2>/dev/null | sort | head -n %(max)d)
      cap=4096
    else
      list=$(find "$d/" -maxdepth 3 -type f -name '*.md' 2>/dev/null | sort | head -n %(max)d)
      cap=%(cap)d
    fi
    printf '%%s\n' "$list" | while IFS= read -r p; do
      [ -n "$p" ] && [ -r "$p" ] || continue
      rel=${p#"$d/"}
      printf '%%s\t' "$i"
      printf '%%s' "$rel" | base64 -w0; printf '\t'
      realpath -- "$p" 2>/dev/null | tr -d '\n' | base64 -w0; printf '\t'
      head -c "$cap" -- "$p" | base64 -w0
      printf '\n'
    done
  fi
  i=$((i+1))
done
"""


async def _scan(client, account: str, home: str, args: List[str]) -> List[Tuple[int, str, str, str]]:
    if not args:
        return []
    script = _SCRIPT % {"max": LIST_MAX, "cap": FILE_MAX}
    command = "set -- " + " ".join(shlex.quote(a) for a in args) + "\n" + script
    got = await client.exec(account, command, shell="bash", cwd=home, timeout_s=20)
    rows: List[Tuple[int, str, str, str]] = []
    for line in str(got.get("stdout") or "").splitlines():
        f = line.split("\t")
        if len(f) != 4:
            continue
        try:
            i = int(f[0])
            rel = base64.b64decode(f[1]).decode("utf-8", "replace")
            real = base64.b64decode(f[2]).decode("utf-8", "replace")
            text = base64.b64decode(f[3]).decode("utf-8", "replace").replace("\x00", "")
        except ValueError:
            continue
        if 0 <= i < len(args):
            rows.append((i, rel, real, text))
    return rows


def _frontmatter(text: str) -> Tuple[Dict[str, Any], str]:
    from services.memory.skill_format import parse_frontmatter
    try:
        return parse_frontmatter(text)
    except Exception:  # noqa: BLE001 — an unreadable header is a file with none
        return {}, text


def _line(value: Any, limit: int = 200) -> str:
    if isinstance(value, list):
        value = ", ".join(str(v) for v in value)
    return " ".join(str(value or "").split())[:limit]


def _first_line(body: str) -> str:
    for line in body.splitlines():
        t = line.strip().lstrip("#").strip()
        if t:
            return t[:120]
    return ""


def command_from(rel: str, text: str, *, source: str, path: str) -> Optional[Command]:
    """A command file as a `Command`, or None for a name it cannot have."""
    if not rel.endswith(".md"):
        return None
    name = rel[:-3].replace("/", ":")
    if not _NAME.match(name) or name in RESERVED:
        return None
    fm, body = _frontmatter(text)
    body = body.strip()
    if not body:
        return None
    return Command(name=name, description=_line(fm.get("description")) or _first_line(body),
                   body=body, source=source, path=path, agent=_line(fm.get("agent"), 80),
                   model=_line(fm.get("model"), 120),
                   argument_hint=_line(fm.get("argument-hint") or fm.get("argument_hint"), 80))


def skill_from(rel: str, text: str, *, path: str) -> Optional[Command]:
    """A skill folder as a command that tells the agent to use it."""
    folder = rel.split("/", 1)[0]
    fm, body = _frontmatter(text)
    name = _line(fm.get("name"), 64) or folder
    if not _NAME.match(name) or name in RESERVED:
        return None
    description = _line(fm.get("description"), 300) or _first_line(body)
    send = (f"Use the skill “{name}”: read {path} first and follow it, opening the files "
            f"beside it that it points to.\n\n$ARGUMENTS")
    return Command(name=name, description=description, body=send, source="skill", path=path,
                   argument_hint="[what to use it on]")


async def _workstation_commands(owner: Optional[str], project: str
                                ) -> Tuple[List[Command], List[Command]]:
    """`(commands, skills)` from the project's folders and the person's own."""
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for

    client, account = workstation_for(owner)
    home = await _home_path(client, account)
    return await read_folders(client, account, home, project)


async def read_folders(client, account: str, home: str, project: str, *, commands: bool = True
                       ) -> Tuple[List[Command], List[Command]]:
    """`(commands, skills)` read in one round trip; `commands=False` reads the
    skill folders alone (the agent's turn needs only those)."""
    from src.agent_tools.workstation_tools import _sensitive

    plan: List[Tuple[str, str]] = []    # (kind, source) per argument
    args: List[str] = []
    for d in PROJECT_DIRS if commands else ():
        plan.append(("c", "project")); args.append("c:" + posixpath.join(project, d))
    for d in USER_DIRS if commands else ():
        plan.append(("c", "user")); args.append("c:" + posixpath.join(home, d))
    for d in PROJECT_SKILL_DIRS:
        plan.append(("s", "project")); args.append("s:" + posixpath.join(project, d))
    for d in USER_SKILL_DIRS:
        plan.append(("s", "user")); args.append("s:" + posixpath.join(home, d))
    commands: List[Command] = []
    skills: List[Command] = []
    for i, rel, real, text in await _scan(client, account, home, args):
        if _sensitive(real or rel):
            continue
        kind, source = plan[i]
        if kind == "c":
            c = command_from(rel, text, source=source, path=real)
            if c:
                commands.append(c)
        else:
            c = skill_from(rel, text, path=real)
            if c:
                skills.append(c)
    return commands, skills


# ── MCP prompts ─────────────────────────────────────────────────────────────

_MCP_TTL_S = 60.0
_mcp_cache: Dict[str, Tuple[float, List[Dict[str, Any]]]] = {}


def _mcp_allowed(owner: Optional[str]) -> bool:
    """Whether this person's turns may reach MCP at all: the agent loop drops
    MCP for anyone with a standing privilege withhold, and so does this."""
    try:
        from src.agent_loop import _standing_withholds
        return not _standing_withholds(owner, delegated_credential=False).privilege
    except Exception:  # noqa: BLE001 — unknown is no
        return False


def _slug(text: str) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "-", str(text or "")).strip("-.")
    return s[:24] or "server"


async def _server_prompts(mgr, server_id: str) -> List[Dict[str, Any]]:
    hit = _mcp_cache.get(server_id)
    if hit and time.monotonic() - hit[0] < _MCP_TTL_S:
        return hit[1]
    session = (getattr(mgr, "_sessions", None) or {}).get(server_id)
    out: List[Dict[str, Any]] = []
    if session is not None:
        try:
            got = await asyncio.wait_for(session.list_prompts(), timeout=5)
            for p in getattr(got, "prompts", None) or ():
                out.append({"name": str(p.name),
                            "description": _line(getattr(p, "description", "") or ""),
                            "arguments": [str(a.name) for a in (getattr(p, "arguments", None) or ())]})
        except Exception as e:  # noqa: BLE001 — a server without prompts has none
            logger.debug("MCP prompts not listed for %s: %s", server_id, type(e).__name__)
    _mcp_cache[server_id] = (time.monotonic(), out)
    return out


async def _mcp_commands(owner: Optional[str]) -> List[Command]:
    from src.tool_utils import get_mcp_manager
    mgr = get_mcp_manager()
    if mgr is None or not _mcp_allowed(owner):
        return []
    out: List[Command] = []
    for server_id in list((getattr(mgr, "_sessions", None) or {}).keys()):
        conn = (getattr(mgr, "_connections", None) or {}).get(server_id) or {}
        server = _slug(conn.get("name") or server_id)
        for p in await _server_prompts(mgr, server_id):
            name = f"mcp:{server}:{_slug(p['name'])}"
            if not _NAME.match(name):
                continue
            out.append(Command(name=name, description=p["description"] or f"{p['name']} from {server}",
                               body="", source="mcp", path=f"{server_id}\n{p['name']}",
                               argument_hint=" ".join(f"<{a}>" for a in p["arguments"])))
    return out


async def _mcp_text(command: Command, arguments: str) -> str:
    from src.tool_utils import get_mcp_manager
    mgr = get_mcp_manager()
    server_id, prompt = command.path.split("\n", 1)
    session = (getattr(mgr, "_sessions", None) or {}).get(server_id) if mgr else None
    if session is None:
        raise CommandError(409, f"The MCP server behind /{command.name} is not connected.")
    names = [a.strip("<>") for a in command.argument_hint.split()]
    parts = _split(arguments)
    values = {n: parts[i] for i, n in enumerate(names) if i < len(parts)}
    if names and len(parts) > len(names):
        values[names[-1]] = " ".join(parts[len(names) - 1:])
    try:
        got = await asyncio.wait_for(session.get_prompt(prompt, values), timeout=20)
    except Exception as e:  # noqa: BLE001 — the server's refusal is the person's to read
        raise CommandError(502, f"/{command.name}: the MCP server did not give the prompt "
                                f"({type(e).__name__}).")
    texts = []
    for m in getattr(got, "messages", None) or ():
        content = getattr(m, "content", None)
        text = getattr(content, "text", None)
        if text is None and getattr(content, "resource", None) is not None:
            text = getattr(content.resource, "text", None)
        if text:
            texts.append(str(text))
    if not texts:
        raise CommandError(502, f"/{command.name}: the MCP server's prompt has no text in it.")
    return "\n\n".join(texts)


# ── listing and expanding ───────────────────────────────────────────────────


class CommandError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


async def commands_for(owner: Optional[str], project: str) -> List[Command]:
    """Every command this person has in this project, each name once, the
    first source winning: project, theirs, skills, Pantheon's, MCP."""
    files, skills = await _workstation_commands(owner, project)
    mcp = await _mcp_commands(owner)
    seen: Dict[str, Command] = {}
    for c in [*files, *skills, *BUILTINS, *mcp]:
        seen.setdefault(c.name, c)
    return sorted(seen.values(), key=lambda c: c.name)[:LIST_MAX]


def _split(arguments: str) -> List[str]:
    try:
        return shlex.split(arguments)
    except ValueError:
        return arguments.split()


def substitute(template: str, arguments: str, *, quote: bool = False) -> str:
    """`$ARGUMENTS` and `$1`…`$n` filled in; quoted for a shell when `quote`."""
    parts = _split(arguments)

    def one(m: "re.Match[str]") -> str:
        key = m.group(1)
        if key == "ARGUMENTS":
            return " ".join(shlex.quote(p) for p in parts) if quote else arguments
        n = int(key)
        value = parts[n - 1] if 1 <= n <= len(parts) else ""
        return shlex.quote(value) if quote else value

    return _ARG.sub(one, template)


async def _run_shell(client, account: str, cwd: str, command: str) -> str:
    try:
        got = await client.exec(account, command, shell="bash", cwd=cwd, timeout_s=SHELL_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 — the message says what did not run
        return f"[`{command}` did not run: {type(e).__name__}]"
    out = (str(got.get("stdout") or "") + str(got.get("stderr") or "")).rstrip("\n")
    if len(out) > SHELL_OUTPUT_MAX:
        out = out[:SHELL_OUTPUT_MAX] + f"\n[… cut at {SHELL_OUTPUT_MAX} characters]"
    code = got.get("exit_code")
    if code not in (0, None):
        out += f"\n[exit {code}]"
    return out


async def expand(owner: Optional[str], project: str, name: str, arguments: str) -> Dict[str, Any]:
    """The message `/name arguments` sends, with the command's agent and model."""
    name = str(name or "").lstrip("/")
    if not _NAME.match(name):
        raise CommandError(400, "A command's name is letters, digits, “.”, “_”, “-” and “:”.")
    arguments = str(arguments or "")
    command = next((c for c in await commands_for(owner, project) if c.name == name), None)
    if command is None:
        raise CommandError(404, f"There is no /{name} in this project. Type / to see the list.")
    if command.source == "mcp":
        text = await _mcp_text(command, arguments)
    else:
        from src.workstation_access import workstation_for
        template = command.body
        snippets = _SHELL.findall(template)
        if len(snippets) > SHELL_MAX:
            raise CommandError(400, f"/{name} runs {len(snippets)} commands; at most {SHELL_MAX} "
                                    "may run for one message.")
        if snippets:
            client, account = workstation_for(owner)
            outputs = [await _run_shell(client, account, project, substitute(s, arguments, quote=True))
                       for s in snippets]
            it = iter(outputs)
            # Placeholders first, so a command's output is never read for `$1`.
            template = _SHELL.sub(lambda _m: "\x00SHELL\x00", template)
            text = substitute(template, arguments)
            text = re.sub("\x00SHELL\x00", lambda _m: next(it), text)
        else:
            text = substitute(template, arguments)
        if "$ARGUMENTS" not in command.body and not re.search(r"\$\d", command.body) and arguments.strip():
            text = f"{text.rstrip()}\n\n{arguments.strip()}"
    agent = command.agent
    if agent and command.source != "mcp" and not agent.startswith("project:"):
        # OpenCode's `agent:` names the project's own agents first; a name the
        # project has none of is a hall agent (`src/agents/summon.py`).
        from src import code_agents
        try:
            found = await code_agents.find(owner, project, agent)
        except Exception:   # noqa: BLE001 — unreadable folders: the hall's
            found = None
        if found is not None:
            agent = found.id
    return {"text": text.strip(), "name": command.name, "source": command.source,
            "agent": agent, "model": command.model}
