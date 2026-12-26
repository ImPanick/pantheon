# SPDX-License-Identifier: AGPL-3.0-or-later
"""Debugging for the Code window and the agent (`code-ide` P7, `B2327`).

A debug adapter (debugpy for Python, gdb or lldb-dap for C, C++ and Rust,
Delve for Go, vscode-js-debug for JavaScript and TypeScript, netcoredbg for
.NET) runs in the person's own workstation, as them, as one of the
workstation's pipe processes, beside the language servers (`src/code_lsp.py`).
This module is its only client and speaks the Debug Adapter Protocol to it.
The Code window's Run and Debug view and the agent's `debug` tool go through
here, so they drive **the same session**: a breakpoint the person sets is the
one the agent's run stops at, and a session the agent starts shows its stack
in the person's window.

What a session may do is what the program being debugged may do: it runs as
the person, in their workstation, like their terminal. So starting one is a
command, and the agent's `debug` tool asks as `bash` does.

Breakpoints belong to the project, not to a session (`_BREAKPOINTS`): set
before anything runs, they are sent to every session in the project when it
starts and whenever they change.
"""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import posixpath
import re
import secrets
import shlex
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from src.background_tasks import spawn_tracked
from src.code_lsp import parse_frames

logger = logging.getLogger(__name__)

#: A debug adapter's process title; the terminal panel leaves these out.
TITLE_PREFIX = "debug adapter: "
#: A program the adapter asked to run in a terminal: shown as a terminal tab.
PROGRAM_TITLE_PREFIX = "debugging: "
#: The most sessions one person keeps at once (a child of one does not count).
MAX_PER_ACCOUNT = 3
#: How long a request waits for its answer.
REQUEST_TIMEOUT_S = 20.0
#: How long `initialize`, the `initialized` event and `launch` may take.
START_TIMEOUT_S = 60.0
#: Output kept per session, in characters, and lines of it in one answer.
OUTPUT_MAX = 400_000
OUTPUT_LINES_MAX = 2000
#: Sessions ended this long ago are forgotten at the next call.
ENDED_KEEP_S = 10 * 60
#: The most breakpoints per file, and files with breakpoints per project.
BREAKPOINTS_PER_FILE = 200
BREAKPOINT_FILES = 500

RELAY = Path(__file__).with_name("code_dap_relay.py")

#: The DAP requests the Code window may send to a session as they are. Each
#: is one the program's own debugger answers, run as the person.
REQUESTS = frozenset({
    "continue", "next", "stepIn", "stepOut", "stepBack", "reverseContinue", "pause",
    "threads", "stackTrace", "scopes", "variables", "evaluate", "setVariable",
    "setExpression", "source", "loadedSources", "modules", "exceptionInfo",
    "setExceptionBreakpoints", "setFunctionBreakpoints", "breakpointLocations",
    "completions", "gotoTargets", "goto", "restartFrame", "restart", "terminate",
    "disconnect", "disassemble", "readMemory", "terminateThreads",
})


class DapError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass(frozen=True)
class Adapter:
    id: str
    name: str
    #: `type` values in a launch configuration that mean this adapter.
    types: Tuple[str, ...]
    #: File endings whose programs it debugs (for the default configurations).
    languages: Tuple[str, ...]
    #: How it is found: shell words, each `{python}`/`{port}` filled in; the
    #: first whose command the workstation has is used.
    commands: Tuple[Tuple[str, ...], ...]
    #: `stdio` (the adapter speaks on its own stdin and stdout), `listen`
    #: (it dials a port we open) or `serve` (it listens on a port we pick).
    transport: str = "stdio"
    #: The `type` sent to the adapter in `launch` (js-debug wants its own).
    launch_type: str = ""
    #: It runs the program the moment `launch` arrives (gdb 14 and 15), so the
    #: breakpoints must be placed before it, however long `initialized` takes.
    runs_on_launch: bool = False


ADAPTERS: Tuple[Adapter, ...] = (
    Adapter("python", "debugpy", ("debugpy", "python"), (".py",),
            (("{python}", "-m", "debugpy.adapter"),)),
    Adapter("gdb", "gdb", ("gdb", "cppdbg", "cppvsdbg"),
            (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".rs", ".f90", ".zig", ".ada", ".adb"),
            (("gdb", "-q", "-nx", "-i", "dap"),), runs_on_launch=True),
    Adapter("lldb", "lldb-dap", ("lldb", "lldb-dap", "lldb-vscode", "codelldb"),
            (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".rs", ".swift", ".m", ".mm"),
            tuple((n,) for n in ("lldb-dap", "lldb-vscode", *(f"lldb-dap-{v}" for v in range(22, 14, -1)),
                                 *(f"lldb-vscode-{v}" for v in range(18, 14, -1))))),
    Adapter("go", "Delve", ("go", "delve", "dlv"), (".go",),
            (("dlv", "dap", "--client-addr=127.0.0.1:{port}"),), transport="listen"),
    Adapter("node", "js-debug", ("node", "pwa-node", "node-terminal", "pwa-chrome", "chrome",
                                 "pwa-msedge", "msedge"),
            (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx"),
            (("js-debug-adapter", "{port}", "127.0.0.1"), ("js-debug", "{port}", "127.0.0.1")),
            transport="serve", launch_type="pwa-node"),
    Adapter("dotnet", "netcoredbg", ("coreclr", "netcoredbg", "clr"), (".cs", ".fs", ".vb"),
            (("netcoredbg", "--interpreter=vscode"),)),
)
_BY_ID = {a.id: a for a in ADAPTERS}
_BY_TYPE = {t: a for a in ADAPTERS for t in a.types}


# ── which adapters the workstation has ─────────────────────────────────────

_FIND = r"""
cd -- "$1" 2>/dev/null || exit 0
shift
PATH="$PWD/node_modules/.bin:$HOME/.local/bin:$PATH"
# `B2645`: the Python tools pack's own environment comes last, after the
# project's and the workstation's Python.
for p in ./.venv/bin/python ./venv/bin/python python3 "$HOME/.local/share/pantheon/packs/python/env/bin/python"; do
  if [ -x "$p" ] || command -v -- "$p" >/dev/null 2>&1; then
    if "$p" -c 'import debugpy' >/dev/null 2>&1; then
      printf 'debugpy\t%s\n' "$p"; break
    fi
  fi
done
if command -v gdb >/dev/null 2>&1 && gdb -q -nx --batch -ex 'python import gdb.dap' >/dev/null 2>&1; then
  printf 'gdb-dap\t%s\n' "$(command -v gdb)"
fi
for c in "$@"; do
  p=$(command -v -- "$c" 2>/dev/null) && printf '%s\t%s\n' "$c" "$p"
done
"""

_FOUND: Dict[Tuple[str, str], Tuple[float, Dict[str, str]]] = {}
_FOUND_TTL_S = 60.0


async def find_commands(client, account: str, root: str) -> Dict[str, str]:
    """What the workstation has: `{command: its path}`, with `debugpy` naming
    the Python that imports it (the project's own `.venv` first) and
    `gdb-dap` present when this gdb speaks DAP (gdb 14 and later)."""
    names = sorted({c[0] for a in ADAPTERS for c in a.commands
                    if not c[0].startswith("{") and c[0] != "gdb"})
    command = "bash -lc " + shlex.quote(_FIND) + " find " + " ".join(
        shlex.quote(a) for a in [root, *names])
    got = await client.exec(account, command, shell="bash", cwd=root, timeout_s=25)
    out: Dict[str, str] = {}
    for line in str(got.get("stdout") or "").splitlines():
        name, _, path = line.partition("\t")
        if name in ("debugpy", "gdb-dap") or name in names:
            if path:
                out[name] = path
    return out


async def _found(client, account: str, root: str, *, fresh: bool = False) -> Dict[str, str]:
    key = (account, root)
    hit = _FOUND.get(key)
    if hit and not fresh and time.monotonic() - hit[0] < _FOUND_TTL_S:
        return hit[1]
    found = await find_commands(client, account, root)
    if len(_FOUND) > 512:
        _FOUND.clear()
    _FOUND[key] = (time.monotonic(), found)
    return found


def command_for(adapter: Adapter, found: Dict[str, str]) -> Optional[List[str]]:
    """The adapter's command as found in the workstation, or None."""
    if adapter.id == "python":
        py = found.get("debugpy")
        return [py, "-m", "debugpy.adapter"] if py else None
    if adapter.id == "gdb":
        return ["gdb", "-q", "-nx", "-i", "dap"] if "gdb-dap" in found else None
    for c in adapter.commands:
        if c[0] in found:
            return list(c)
    return None


async def adapters(client, account: str, root: str) -> List[Dict[str, Any]]:
    found = await _found(client, account, root, fresh=True)
    out = []
    for a in ADAPTERS:
        cmd = command_for(a, found)
        out.append({"id": a.id, "name": a.name, "types": list(a.types),
                    "extensions": list(a.languages), "found": cmd is not None,
                    "command": " ".join(cmd) if cmd else ""})
    return out


# ── launch.json, as VS Code writes it ───────────────────────────────────────

def strip_jsonc(text: str) -> str:
    """JSON with comments and trailing commas (`launch.json`, `tasks.json`)
    made into JSON: comments and the commas before `]` or `}` removed, string
    contents untouched."""
    out: List[str] = []
    i, n = 0, len(text)
    in_str = False
    while i < n:
        ch = text[i]
        if in_str:
            out.append(ch)
            if ch == "\\" and i + 1 < n:
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_str = False
            i += 1
            continue
        if ch == '"':
            in_str = True
            out.append(ch)
            i += 1
            continue
        if text.startswith("//", i):
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        if text.startswith("/*", i):
            j = text.find("*/", i + 2)
            i = n if j < 0 else j + 2
            continue
        out.append(ch)
        i += 1
    joined = "".join(out)
    # A comma followed only by space before a closing bracket (outside strings:
    # strings were copied whole, and a `,]` inside one is left as text).
    result: List[str] = []
    in_str = False
    k = 0
    while k < len(joined):
        ch = joined[k]
        if in_str:
            result.append(ch)
            if ch == "\\" and k + 1 < len(joined):
                result.append(joined[k + 1])
                k += 2
                continue
            if ch == '"':
                in_str = False
            k += 1
            continue
        if ch == '"':
            in_str = True
        elif ch == ",":
            m = k + 1
            while m < len(joined) and joined[m] in " \t\r\n":
                m += 1
            if m < len(joined) and joined[m] in "]}":
                k += 1
                continue
        result.append(ch)
        k += 1
    return "".join(result)


def parse_jsonc(text: str) -> Any:
    return json.loads(strip_jsonc(text.lstrip("﻿")))


_VAR = re.compile(r"\$\{([^}]*)\}")


def substitute(value: Any, scope: Dict[str, str]) -> Any:
    """`${workspaceFolder}`, `${file}` and VS Code's other variables filled
    in, through lists and maps. `${command:pickProcess}` is filled from
    `scope["pickProcess"]` when the person picked one; any other command or
    input is refused, by name."""
    if isinstance(value, str):
        def one(m: "re.Match[str]") -> str:
            name = m.group(1)
            if name in scope:
                return scope[name]
            if name.startswith("env:"):
                return ""
            if name == "command:pickProcess" and scope.get("pickProcess"):
                return scope["pickProcess"]
            if name.startswith(("command:", "input:", "config:")):
                raise DapError(400, f"This configuration asks for ${{{name}}}, which Pantheon "
                                    "does not fill in. Write the value into it instead.")
            raise DapError(400, f"${{{name}}} is not a variable Pantheon knows.")
        return _VAR.sub(one, value)
    if isinstance(value, list):
        return [substitute(v, scope) for v in value]
    if isinstance(value, dict):
        return {k: substitute(v, scope) for k, v in value.items()}
    return value


def scope_for(root: str, rel_file: str = "", line: int = 0, home: str = "",
              process: str = "") -> Dict[str, str]:
    full = posixpath.join(root, rel_file) if rel_file else ""
    base = posixpath.basename(full)
    stem, ext = posixpath.splitext(base)
    scope = {
        "workspaceFolder": root, "workspaceRoot": root,
        "workspaceFolderBasename": posixpath.basename(root),
        "file": full, "relativeFile": rel_file, "fileBasename": base,
        "fileBasenameNoExtension": stem, "fileExtname": ext,
        "fileDirname": posixpath.dirname(full) if full else root,
        "relativeFileDirname": posixpath.dirname(rel_file) if rel_file else "",
        "fileWorkspaceFolder": root, "cwd": root, "pathSeparator": "/",
        "lineNumber": str(line or ""), "selectedText": "", "userHome": home,
        "defaultBuildTask": "",
    }
    if process:
        scope["pickProcess"] = process
    return scope


def default_configs(found: Dict[str, str]) -> List[Dict[str, Any]]:
    """A configuration for the file in front, for each adapter the workstation
    has — what a project with no `launch.json` starts from."""
    out: List[Dict[str, Any]] = []
    if command_for(_BY_ID["python"], found):
        out += [
            {"name": "Python: the file in front", "type": "debugpy", "request": "launch",
             "program": "${file}", "cwd": "${workspaceFolder}", "console": "internalConsole",
             "justMyCode": True},
            {"name": "Python: the tests in the file in front", "type": "debugpy",
             "request": "launch", "module": "pytest", "args": ["-q", "${file}"],
             "cwd": "${workspaceFolder}", "console": "internalConsole", "justMyCode": False},
        ]
    for aid in ("gdb", "lldb"):
        if command_for(_BY_ID[aid], found):
            out += [
                {"name": f"C, C++ or Rust ({_BY_ID[aid].name}): the program built from the file "
                         "in front", "type": aid, "request": "launch",
                 "program": "${fileDirname}/${fileBasenameNoExtension}", "args": [],
                 "cwd": "${workspaceFolder}"},
                {"name": f"Attach {_BY_ID[aid].name} to a running process", "type": aid,
                 "request": "attach", "pid": "${command:pickProcess}"},
            ]
            break
    if command_for(_BY_ID["go"], found):
        out.append({"name": "Go: the package of the file in front", "type": "go",
                    "request": "launch", "mode": "debug", "program": "${fileDirname}"})
        out.append({"name": "Go: the tests of the file in front", "type": "go",
                    "request": "launch", "mode": "test", "program": "${fileDirname}"})
    if command_for(_BY_ID["node"], found):
        out.append({"name": "Node: the file in front", "type": "node", "request": "launch",
                    "program": "${file}", "cwd": "${workspaceFolder}"})
    return out


async def _read_text(client, account: str, path: str, limit: int = 1_000_000) -> Optional[str]:
    try:
        got = await client.read(account, path)
    except Exception:  # noqa: BLE001 — a file that is not there is no configuration
        return None
    data = got.get("data") if isinstance(got, dict) else None
    if not isinstance(data, (bytes, bytearray)) or len(data) > limit:
        return None
    return bytes(data).decode("utf-8", "replace")


async def _exists(client, account: str, path: str) -> bool:
    try:
        await client.read(account, path, max_bytes=1)
        return True
    except Exception:  # noqa: BLE001 — not there, or not readable: not a marker either way
        return False


async def configs(client, account: str, root: str) -> Dict[str, Any]:
    """The project's own configurations (`.vscode/launch.json`), then the
    defaults for the adapters found; each says which adapter runs it and
    whether the workstation has it."""
    found = await _found(client, account, root)
    own: List[Dict[str, Any]] = []
    problem = ""
    text = await _read_text(client, account, posixpath.join(root, ".vscode", "launch.json"))
    if text is not None:
        try:
            doc = parse_jsonc(text)
            items = doc.get("configurations") if isinstance(doc, dict) else None
            own = [c for c in (items or []) if isinstance(c, dict) and c.get("name")][:100]
        except ValueError as e:
            problem = f".vscode/launch.json could not be read: {e}"
    out = []
    for source, items in (("launch.json", own), ("default", default_configs(found))):
        for c in items:
            a = _BY_TYPE.get(str(c.get("type") or ""))
            out.append({"name": str(c.get("name"))[:200], "source": source,
                        "adapter": a.id if a else None,
                        "found": bool(a and command_for(a, found)),
                        "request": str(c.get("request") or "launch"),
                        "config": c})
    return {"configs": out, "problem": problem}


def prepare(config: Dict[str, Any], scope: Dict[str, str]) -> Tuple[Adapter, str, Dict[str, Any]]:
    """The adapter, `launch` or `attach`, and the arguments to send: the
    configuration with its variables filled in and the few keys adapters
    name differently put in the one this adapter reads."""
    if not isinstance(config, dict):
        raise DapError(400, "A debug configuration is an object.")
    a = _BY_TYPE.get(str(config.get("type") or ""))
    if a is None:
        known = ", ".join(sorted(_BY_TYPE))
        raise DapError(400, f"“{config.get('type')}” is not a debugger Pantheon runs. "
                            f"It runs {known}.")
    request = str(config.get("request") or "launch")
    if request not in ("launch", "attach"):
        raise DapError(400, "A configuration's request is launch or attach.")
    args = substitute({k: v for k, v in config.items()
                       if k not in ("preLaunchTask", "postDebugTask", "presentation",
                                    "internalConsoleOptions", "windows", "osx")}, scope)
    linux = args.pop("linux", None)
    if isinstance(linux, dict):
        args.update(linux)
    if a.id in ("gdb", "lldb"):
        if "stopAtEntry" in args and a.id == "gdb":
            args["stopAtBeginningOfMainSubprogram"] = bool(args.pop("stopAtEntry"))
        if "stopAtEntry" in args and a.id == "lldb":
            args["stopOnEntry"] = bool(args.pop("stopAtEntry"))
        if "processId" in args and "pid" not in args:
            args["pid"] = args.pop("processId")
        if isinstance(args.get("pid"), str) and args["pid"].strip().isdigit():
            args["pid"] = int(args["pid"])
        if isinstance(args.get("environment"), list) and "env" not in args:
            args["env"] = {e.get("name"): e.get("value") for e in args.pop("environment")
                           if isinstance(e, dict) and e.get("name")}
    if a.id == "python":
        if isinstance(args.get("processId"), str) and args["processId"].strip().isdigit():
            args["processId"] = int(args["processId"])
        if args.get("console") in (None, "", "externalTerminal"):
            args["console"] = "internalConsole"
    if a.launch_type:
        args["type"] = a.launch_type if args.get("type") in ("node", None) else args["type"]
    args.setdefault("cwd", scope.get("workspaceFolder", ""))
    if a.id == "gdb" and request == "attach":
        args.pop("cwd", None)
    return a, request, args


# ── tasks: package.json scripts, Makefiles, .vscode/tasks.json ────────────

_MAKE_TARGET = re.compile(r"^([A-Za-z0-9][A-Za-z0-9_.\-/]*)\s*:(?!=)", re.M)


async def tasks(client, account: str, root: str) -> Dict[str, Any]:
    """What the project knows how to run: each task's name, where it came
    from and the shell command that runs it in the project's folder."""
    out: List[Dict[str, Any]] = []
    problems: List[str] = []
    j = posixpath.join

    text = await _read_text(client, account, j(root, "package.json"))
    if text is not None:
        try:
            pkg = json.loads(text)
            scripts = pkg.get("scripts") if isinstance(pkg, dict) else None
        except ValueError:
            scripts = None
            problems.append("package.json could not be read.")
        if isinstance(scripts, dict):
            runner = "npm run"
            for lock, word in (("pnpm-lock.yaml", "pnpm run"), ("yarn.lock", "yarn run"),
                               ("bun.lockb", "bun run"), ("bun.lock", "bun run")):
                if await _exists(client, account, j(root, lock)):
                    runner = word
                    break
            for name in list(scripts)[:100]:
                if isinstance(name, str) and isinstance(scripts[name], str):
                    # Named as VS Code names a detected script, so a
                    # `preLaunchTask: "npm: build"` finds it.
                    out.append({"name": f"npm: {name}", "source": "package.json",
                                "command": f"{runner} {shlex.quote(name)}",
                                "detail": scripts[name][:200]})
    for mk in ("Makefile", "makefile", "GNUmakefile"):
        text = await _read_text(client, account, j(root, mk))
        if text is None:
            continue
        seen = set()
        for m in _MAKE_TARGET.finditer(text):
            name = m.group(1)
            if name in seen or name.startswith(".") or "%" in name:
                continue
            seen.add(name)
            out.append({"name": f"make: {name}", "source": mk, "command": f"make {shlex.quote(name)}",
                        "detail": ""})
            if len(seen) >= 100:
                break
        break
    text = await _read_text(client, account, j(root, ".vscode", "tasks.json"))
    if text is not None:
        try:
            doc = parse_jsonc(text)
            for t in (doc.get("tasks") if isinstance(doc, dict) else None) or []:
                if not isinstance(t, dict):
                    continue
                cmd = task_command(t, scope_for(root))
                if cmd:
                    out.append({"name": str(t.get("label") or t.get("taskName") or cmd)[:200],
                                "source": "tasks.json", "command": cmd,
                                "detail": str(t.get("detail") or "")[:200],
                                "group": t.get("group") if isinstance(t.get("group"), str)
                                else (t.get("group") or {}).get("kind")
                                if isinstance(t.get("group"), dict) else None})
        except (ValueError, DapError) as e:
            problems.append(f".vscode/tasks.json could not be read: {e}")
    for marker, items in (("Cargo.toml", (("cargo build", "build"), ("cargo test", "test"),
                                          ("cargo run", "run"))),
                          ("go.mod", (("go build ./...", "build"), ("go test ./...", "test"))),
                          ("pyproject.toml", (("python3 -m pytest", "test"),))):
        if await _exists(client, account, j(root, marker)):
            for cmd, group in items:
                out.append({"name": cmd, "source": marker, "command": cmd, "detail": "",
                            "group": group})
    out += await _more_tasks(client, account, root)
    return {"tasks": out, "problems": problems}


async def _more_tasks(client, account: str, root: str) -> List[Dict[str, Any]]:
    """`code-ide` P34 (`B2645`): run configurations found from the project for
    the languages the packs bring: a .NET solution or project, a Swift
    package, a Dart or Flutter app, Maven, Gradle and CMake."""
    try:
        listed = await client.list(account, root)
    except Exception:  # noqa: BLE001 — a folder that can't be listed has no more tasks
        return []
    names = {str(e.get("path") or "").strip("/").rsplit("/", 1)[-1]
             for e in (listed.get("entries") or []) if isinstance(e, dict)}
    out: List[Dict[str, Any]] = []

    def add(source: str, rows) -> None:
        for cmd, group in rows:
            out.append({"name": cmd, "source": source, "command": cmd, "detail": "", "group": group})

    dotnet = sorted(n for n in names if n.endswith((".sln", ".slnx")))
    projects = sorted(n for n in names if n.endswith((".csproj", ".fsproj", ".vbproj")))
    if dotnet or projects:
        target = dotnet[0] if len(dotnet) == 1 else projects[0] if len(projects) == 1 and not dotnet else ""
        arg = f" {shlex.quote(target)}" if target else ""
        add(target or "dotnet", [(f"dotnet build{arg}", "build"), (f"dotnet test{arg}", "test")])
        if projects and not dotnet:
            add(projects[0], [(f"dotnet run --project {shlex.quote(projects[0])}", "run")])
    if "Package.swift" in names:
        add("Package.swift", [("swift build", "build"), ("swift test", "test"), ("swift run", "run")])
    if "pubspec.yaml" in names:
        text = await _read_text(client, account, posixpath.join(root, "pubspec.yaml")) or ""
        tool = "flutter" if re.search(r"^\s*flutter\s*:", text, re.M) else "dart"
        add("pubspec.yaml", [(f"{tool} pub get", "build"), (f"{tool} test", "test"),
                             (f"{tool} run" if tool == "dart" else "flutter run", "run")])
    if "pom.xml" in names:
        mvn = "./mvnw" if "mvnw" in names else "mvn"
        add("pom.xml", [(f"{mvn} -q package", "build"), (f"{mvn} -q test", "test")])
    if names & {"build.gradle", "build.gradle.kts"}:
        gradle = "./gradlew" if "gradlew" in names else "gradle"
        add("build.gradle.kts" if "build.gradle.kts" in names else "build.gradle",
            [(f"{gradle} build", "build"), (f"{gradle} test", "test")])
    if "CMakeLists.txt" in names:
        add("CMakeLists.txt", [("cmake -S . -B build && cmake --build build", "build"),
                               ("ctest --test-dir build", "test")])
    return out


def task_command(task: Dict[str, Any], scope: Dict[str, str]) -> str:
    """A `tasks.json` task as one shell line, or "" for a kind Pantheon does
    not run (an extension's own task type)."""
    kind = task.get("type") or "shell"
    if kind not in ("shell", "process"):
        return ""
    linux = task.get("linux")
    t = {**task, **linux} if isinstance(linux, dict) else task
    command = t.get("command")
    if isinstance(command, dict):
        command = command.get("value")
    if not isinstance(command, str) or not command.strip():
        return ""
    words = []
    for a in t.get("args") or []:
        if isinstance(a, dict):
            a = a.get("value")
        if isinstance(a, str):
            words.append(a)
    command = substitute(command, scope)
    words = substitute(words, scope)
    line = command if kind == "shell" and not words else shlex.join([command, *words]) \
        if kind == "process" else " ".join([command, *(shlex.quote(w) for w in words)])
    opts = t.get("options") if isinstance(t.get("options"), dict) else {}
    cwd = opts.get("cwd") if isinstance(opts.get("cwd"), str) else None
    if cwd:
        line = f"cd {shlex.quote(substitute(cwd, scope))} && {line}"
    return line


async def run_task(client, account: str, root: str, name: str) -> Dict[str, Any]:
    """`preLaunchTask`: the named task run to its end, its exit code and the
    end of its output — a launch whose build failed does not start."""
    found = await tasks(client, account, root)
    # A task of `tasks.json` comes first: its label is the one a launch names.
    named = [t for t in found["tasks"] if t["name"] == name]
    task = next((t for t in named if t["source"] == "tasks.json"), named[0] if named else None)
    if task is None:
        raise DapError(404, f"The task “{name}” is not in this project.")
    got = await client.exec(account, "bash -lc " + shlex.quote(task["command"]), shell="bash",
                            cwd=root, timeout_s=600)
    out = (str(got.get("stdout") or "") + str(got.get("stderr") or ""))[-4000:]
    return {"exit_code": got.get("exit_code"), "output": out, "command": task["command"]}


# ── breakpoints: the project's, not a session's ─────────────────────────────

_BREAKPOINTS: Dict[Tuple[str, str], Dict[str, List[Dict[str, Any]]]] = {}


def clean_breakpoints(items: Any) -> List[Dict[str, Any]]:
    if not isinstance(items, list) or len(items) > BREAKPOINTS_PER_FILE:
        raise DapError(400, f"“breakpoints” is a list of up to {BREAKPOINTS_PER_FILE}.")
    out: Dict[int, Dict[str, Any]] = {}
    for b in items:
        if not isinstance(b, dict):
            raise DapError(400, "A breakpoint is {line, condition?, hitCondition?, logMessage?}.")
        line = b.get("line")
        if isinstance(line, bool) or not isinstance(line, int) or not 1 <= line <= 10_000_000:
            raise DapError(400, "A breakpoint's line counts from 1.")
        one: Dict[str, Any] = {"line": line}
        for k in ("condition", "hitCondition", "logMessage"):
            v = b.get(k)
            if v is None or v == "":
                continue
            if not isinstance(v, str) or len(v) > 2000:
                raise DapError(400, f"A breakpoint's {k} is text, up to 2000 characters.")
            one[k] = v
        if b.get("enabled") is False:
            one["enabled"] = False
        out[line] = one
    return [out[k] for k in sorted(out)]


def breakpoints(account: str, root: str) -> Dict[str, List[Dict[str, Any]]]:
    return {k: [dict(b) for b in v] for k, v in _BREAKPOINTS.get((account, root), {}).items()}


def breakpoints_state(account: str, root: str) -> Dict[str, List[Dict[str, Any]]]:
    """The project's breakpoints, each with whether a running debugger placed
    it (`verified`: None when no session is running)."""
    live = _sessions_in(account, root)
    out: Dict[str, List[Dict[str, Any]]] = {}
    for rel, items in _BREAKPOINTS.get((account, root), {}).items():
        seen = next((s.verified.get(rel) for s in live if rel in s.verified), None) or []
        by_line = {b.get("line"): b for b in seen}
        out[rel] = [{**b, "verified": by_line.get(b["line"], {}).get("verified"),
                     "actual_line": by_line.get(b["line"], {}).get("actual_line", b["line"]),
                     "message": by_line.get(b["line"], {}).get("message", "")}
                    for b in items]
    return out


async def set_breakpoints(account: str, root: str, rel: str, items: Any) -> Dict[str, Any]:
    """A file's breakpoints replaced, sent to every session in the project;
    each one comes back with whether the debugger could place it (`verified`)
    and the line it really went on."""
    clean = clean_breakpoints(items)
    store = _BREAKPOINTS.setdefault((account, root), {})
    if clean:
        if rel not in store and len(store) >= BREAKPOINT_FILES:
            raise DapError(400, f"Breakpoints are kept in up to {BREAKPOINT_FILES} files.")
        store[rel] = clean
    else:
        store.pop(rel, None)
    placed: Optional[List[Dict[str, Any]]] = None
    for s in _sessions_in(account, root):
        try:
            got = await s.send_breakpoints(rel)
            if placed is None:
                placed = got
        except DapError as e:
            logger.debug("breakpoints not sent to %s: %s", s.id, e.message)
    return {"path": rel, "breakpoints": placed if placed is not None
            else [{**b, "verified": None} for b in clean]}


# ── a session ──────────────────────────────────────────────────────────────

class Session:
    """One program under one debugger."""

    def __init__(self, client, account: str, root: str, adapter: Adapter, argv: Sequence[str],
                 name: str, *, parent: Optional["Session"] = None):
        self.client = client
        self.account = account
        self.root = root
        self.adapter = adapter
        self.argv = list(argv)
        self.name = name
        self.parent = parent
        self.id = secrets.token_hex(8)
        self.pid: Optional[str] = None
        self.alive = False
        self.status = "starting"           # starting, running, stopped, ended
        self.stopped: Dict[str, Any] = {}
        #: Counts stops, so a resume that failed knows whether a new one came.
        self.stops = 0
        self.threads: Dict[int, str] = {}
        self.capabilities: Dict[str, Any] = {}
        self.output: List[Dict[str, Any]] = []
        self.out_base = 0                  # how many lines have been dropped from the front
        self.out_chars = 0
        self.exit_code: Optional[int] = None
        self.why_ended = ""
        self.ended_at = 0.0
        self.started_by = ""
        self.port: Optional[int] = None
        self.program_procs: List[str] = []
        self.children: List["Session"] = []
        self.started = time.time()
        self.last_used = time.monotonic()
        self.seq = 0                       # bumped on every change worth a look
        self._next = 0
        self._pending: Dict[int, asyncio.Future] = {}
        self._buf = bytearray()
        self._since = 0
        self._err_since = 0
        self._reader: Optional[asyncio.Task] = None
        self._initialized = asyncio.Event()
        self._changed = asyncio.Condition()
        self._write_lock = asyncio.Lock()
        self.loop: Optional[asyncio.AbstractEventLoop] = None
        self.verified: Dict[str, List[Dict[str, Any]]] = {}

    # -- process -------------------------------------------------------------

    def _command(self) -> str:
        words = " ".join(shlex.quote(a) for a in self.argv)
        prefix = 'PATH="$PWD/node_modules/.bin:$HOME/.local/bin:$PATH"; '
        if self.adapter.transport == "stdio" and self.parent is None:
            return prefix + "exec " + words
        relay = shlex.quote(RELAY.read_text(encoding="utf-8"))
        mode = "connect" if self.parent is not None else self.adapter.transport
        return prefix + f"exec python3 -I -c {relay} {mode} {words}"

    async def open(self) -> None:
        got = await self.client.proc("proc_open", self.account, {
            "kind": "pipe", "command": self._command(), "cwd": self.root,
            "title": f"{TITLE_PREFIX}{self.adapter.name} · {self.name}"[:200]})
        self.pid = got["id"]
        self.alive = True
        self.loop = asyncio.get_running_loop()
        self._reader = asyncio.create_task(self._read_loop())

    async def close(self, *, terminate: bool = True) -> None:
        was = self.alive and self.loop is asyncio.get_running_loop()
        if was and terminate:
            try:
                await asyncio.wait_for(self.request(
                    "disconnect", {"terminateDebuggee": self.started_by != "attach",
                                   "restart": False}, timeout=3), 4)
            except Exception:  # noqa: BLE001 — closing is best effort; the kill follows
                pass
        self.alive = False
        for child in list(self.children):
            await child.close(terminate=terminate)
        for pid in [self.pid, *self.program_procs]:
            if not pid:
                continue
            try:
                await self.client.proc("proc_close", self.account, {"id": pid})
            except Exception:  # noqa: BLE001
                pass
        if self._reader and not self._reader.done() and self.loop is asyncio.get_running_loop():
            self._reader.cancel()
        self._fail_pending(f"The {self.adapter.name} session ended.")
        await self._ended("")

    def _fail_pending(self, why: str) -> None:
        for fut in self._pending.values():
            if not fut.done():
                try:
                    fut.set_exception(DapError(503, why))
                except RuntimeError:  # its loop is closed: nobody is left to tell
                    pass
        self._pending.clear()

    async def _ended(self, why: str) -> None:
        if self.status != "ended":
            self.status = "ended"
            self.ended_at = time.monotonic()
            if why and not self.why_ended:
                self.why_ended = why
            await self._bump()

    async def _bump(self) -> None:
        self.seq += 1
        async with self._changed:
            self._changed.notify_all()

    async def _read_loop(self) -> None:
        try:
            while self.alive:
                got = await self.client.proc("proc_read", self.account, {
                    "id": self.pid, "since": self._since, "wait_ms": 20_000})
                data = base64.b64decode(got.get("data_b64") or "")
                if got.get("dropped"):
                    self._buf.clear()
                self._since = int(got.get("next") or self._since)
                if data:
                    self._buf.extend(data)
                    for msg in parse_frames(self._buf):
                        try:
                            await self._handle(msg)
                        except Exception:  # noqa: BLE001 — one odd message never ends the session
                            logger.debug("debug adapter message not handled", exc_info=True)
                if self.port is None and self.adapter.transport != "stdio":
                    await self._learn_port()
                if not got.get("running", True):
                    self.why_ended = self.why_ended or await self._stderr_tail()
                    break
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — a lost workstation ends the session
            self.why_ended = self.why_ended or str(e)[:300]
        self.alive = False
        self._fail_pending(self.ended_sentence())
        await self._ended(self.why_ended)

    async def _learn_port(self) -> None:
        try:
            got = await self.client.proc("proc_read", self.account, {
                "id": self.pid, "stream": "err", "since": self._err_since, "max_bytes": 8000})
        except Exception:  # noqa: BLE001 — the port is only needed for a child session
            return
        self._err_since = int(got.get("next") or self._err_since)
        text = base64.b64decode(got.get("data_b64") or "").decode("utf-8", "replace")
        m = re.search(r"PANTHEON-DAP-PORT (\d+)", text)
        if m:
            self.port = int(m.group(1))

    async def _stderr_tail(self) -> str:
        try:
            got = await self.client.proc("proc_read", self.account, {
                "id": self.pid, "stream": "err", "since": 0, "max_bytes": 4000})
            text = base64.b64decode(got.get("data_b64") or "").decode("utf-8", "replace")
            text = re.sub(r"PANTHEON-DAP-PORT \d+", "", text)
            return " ".join(text.split())[-300:]
        except Exception:  # noqa: BLE001
            return ""

    def ended_sentence(self) -> str:
        why = f" It said: {self.why_ended}" if self.why_ended else ""
        return f"The {self.adapter.name} debugger stopped.{why}"

    async def _send(self, msg: Dict[str, Any]) -> None:
        if not self.alive:
            raise DapError(409, self.ended_sentence())
        body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        data = b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body
        async with self._write_lock:
            await self.client.proc("proc_write", self.account, {
                "id": self.pid, "data_b64": base64.b64encode(data).decode()})

    def send_request(self, command: str, arguments: Any) -> "asyncio.Future":
        """Send now and return the answer's future (for `launch`, whose answer
        some adapters give only after `configurationDone`)."""
        self._next += 1
        rid = self._next
        fut = asyncio.get_running_loop().create_future()
        self._pending[rid] = fut
        self.last_used = time.monotonic()

        async def go():
            try:
                await self._send({"seq": rid, "type": "request", "command": command,
                                  "arguments": arguments if arguments is not None else {}})
            except Exception as e:  # noqa: BLE001
                if not fut.done():
                    fut.set_exception(e if isinstance(e, DapError) else DapError(503, str(e)))
        fut._send_task = asyncio.ensure_future(go())   # type: ignore[attr-defined]
        fut._rid = rid                                 # type: ignore[attr-defined]
        return fut

    async def request(self, command: str, arguments: Any = None, *,
                      timeout: float = REQUEST_TIMEOUT_S) -> Any:
        fut = self.send_request(command, arguments)
        try:
            return await asyncio.wait_for(fut, timeout)
        except asyncio.TimeoutError:
            raise DapError(504, f"The {self.adapter.name} debugger did not answer {command} "
                                f"in {int(timeout)} seconds.")
        finally:
            self._pending.pop(getattr(fut, "_rid", None), None)

    async def _respond(self, req: Dict[str, Any], body: Any = None, *, message: str = "") -> None:
        msg: Dict[str, Any] = {"seq": 0, "type": "response", "request_seq": req.get("seq"),
                               "command": req.get("command"), "success": not message}
        if message:
            msg["message"] = message
        if body is not None:
            msg["body"] = body
        await self._send(msg)

    async def _handle(self, msg: Dict[str, Any]) -> None:
        kind = msg.get("type")
        if kind == "response":
            fut = self._pending.get(msg.get("request_seq"))
            if fut and not fut.done():
                if msg.get("success") is False:
                    said = msg.get("message") or ""
                    err = ((msg.get("body") or {}).get("error") or {})
                    detail = err.get("format") if isinstance(err, dict) else ""
                    fut.set_exception(DapError(502, f"The {self.adapter.name} debugger said: "
                                                    f"{str(detail or said or 'no')[:400]}"))
                else:
                    fut.set_result(msg.get("body") or {})
            return
        if kind == "request":
            await self._reverse(msg)
            return
        if kind != "event":
            return
        event = msg.get("event")
        body = msg.get("body") or {}
        if event == "initialized":
            self._initialized.set()
        elif event == "stopped":
            self.stops += 1
            self.status = "stopped"
            self.stopped = {"reason": body.get("reason") or "", "thread": body.get("threadId"),
                            "description": body.get("description") or "",
                            "text": body.get("text") or "",
                            "all": bool(body.get("allThreadsStopped")),
                            "breakpoints": body.get("hitBreakpointIds") or []}
            await self._bump()
        elif event == "continued":
            self.status = "running"
            self.stopped = {}
            await self._bump()
        elif event == "thread":
            tid = body.get("threadId")
            if body.get("reason") == "exited":
                self.threads.pop(tid, None)
            elif isinstance(tid, int):
                self.threads.setdefault(tid, f"Thread {tid}")
        elif event == "output":
            if body.get("category") != "telemetry":
                self._add_output(str(body.get("category") or "console"),
                                 str(body.get("output") or ""))
                await self._bump()
        elif event == "exited":
            self.exit_code = body.get("exitCode")
            self._add_output("console", f"The program exited with code {self.exit_code}.\n")
            await self._bump()
        elif event == "terminated":
            await self._ended("")
        elif event == "breakpoint":
            bp = body.get("breakpoint") or {}
            for items in self.verified.values():
                for b in items:
                    if bp.get("id") is not None and b.get("id") == bp.get("id"):
                        b["verified"] = bool(bp.get("verified"))
                        b["actual_line"] = bp.get("line") or b["actual_line"]
            await self._bump()
        elif event == "process":
            if self.status == "starting":
                self.status = "running"
            await self._bump()

    def _add_output(self, category: str, text: str) -> None:
        if not text:
            return
        self.output.append({"category": category, "text": text[:20_000]})
        self.out_chars += len(text)
        while self.out_chars > OUTPUT_MAX and len(self.output) > 1:
            gone = self.output.pop(0)
            self.out_chars -= len(gone["text"])
            self.out_base += 1

    async def _reverse(self, req: Dict[str, Any]) -> None:
        """What an adapter asks of its client: a program run in a terminal (a
        tab in the Code window's terminal panel, where its input goes), or a
        child session (js-debug's processes). Anything else is refused."""
        command = req.get("command")
        args = req.get("arguments") or {}
        if command == "runInTerminal":
            argv = args.get("args")
            if not isinstance(argv, list) or not argv or not all(isinstance(a, str) for a in argv):
                await self._respond(req, message="runInTerminal needs args.")
                return
            env = {k: v for k, v in (args.get("env") or {}).items()
                   if isinstance(k, str) and isinstance(v, str) and k and "=" not in k}
            try:
                got = await self.client.proc("proc_open", self.account, {
                    "kind": "pty", "argv": argv, "cwd": args.get("cwd") or self.root,
                    "env": env, "title": f"{PROGRAM_TITLE_PREFIX}{self.name}"[:200]})
                self.program_procs.append(got["id"])
                await self._respond(req, {})
            except Exception as e:  # noqa: BLE001 — told to the adapter, which says so
                await self._respond(req, message=f"The terminal could not be opened: {e}")
            return
        if command == "startDebugging":
            await self._respond(req, {})
            spawn_tracked(self._child(args))
            return
        await self._respond(req, message=f"Pantheon does not answer {command}.")

    async def _child(self, args: Dict[str, Any]) -> None:
        if self.port is None:
            await self._learn_port()
        if self.port is None:
            self._add_output("stderr", "A child session could not be started: the debugger's "
                                       "port is not known.\n")
            await self._bump()
            return
        config = dict(args.get("configuration") or {})
        child = Session(self.client, self.account, self.root, self.adapter, [str(self.port)],
                        str(config.get("name") or self.name), parent=self)
        child.started_by = self.started_by
        try:
            await child.open()
            await child.begin(str(args.get("request") or "launch"), config)
            self.children.append(child)
            _SESSIONS[(self.account, child.id)] = child
        except Exception as e:  # noqa: BLE001 — the parent says so in its output
            self._add_output("stderr", f"A child session did not start: {e}\n")
            await child.close(terminate=False)
        await self._bump()

    # -- the protocol's start ------------------------------------------------

    async def begin(self, request: str, args: Dict[str, Any]) -> None:
        """initialize, then launch or attach, then the project's breakpoints,
        then configurationDone; the launch's own answer is waited for last
        (debugpy gives it only after configurationDone)."""
        self.started_by = request
        init = await self.request("initialize", {
            "clientID": "pantheon", "clientName": "Pantheon", "adapterID": self.adapter.id,
            "pathFormat": "path", "linesStartAt1": True, "columnsStartAt1": True,
            "supportsVariableType": True, "supportsVariablePaging": False,
            "supportsRunInTerminalRequest": True, "supportsStartDebuggingRequest": True,
            "supportsProgressReporting": False, "supportsInvalidatedEvent": False,
            "supportsMemoryReferences": False, "locale": "en"}, timeout=START_TIMEOUT_S)
        self.capabilities = init or {}
        # Most adapters say `initialized` straight after `initialize`, and some
        # (gdb 14 and 15) run the program the moment `launch` arrives: so when
        # it comes at once, the breakpoints go first. debugpy says it only
        # after `launch`, and answers `launch` only after `configurationDone`.
        # A loaded machine can be slow to say it: an adapter that runs on
        # `launch` is waited for as long as a start may take, not 1.5 seconds,
        # or the program would run past breakpoints not yet placed.
        try:
            await asyncio.wait_for(self._initialized.wait(),
                                   START_TIMEOUT_S if self.adapter.runs_on_launch else 1.5)
        except asyncio.TimeoutError:  # some adapters send it only after launch; `early` says which
            pass
        early = self._initialized.is_set()
        if early:
            await self._configure()
        launched = self.send_request(request, args)
        try:
            if not early:
                waiter = asyncio.ensure_future(self._initialized.wait())
                done, _ = await asyncio.wait({waiter, launched}, timeout=START_TIMEOUT_S,
                                             return_when=asyncio.FIRST_COMPLETED)
                if not done:
                    waiter.cancel()
                    raise DapError(504, f"The {self.adapter.name} debugger did not get ready in "
                                        f"{int(START_TIMEOUT_S)} seconds.")
                if launched in done and launched.exception() is not None:
                    waiter.cancel()
                    raise launched.exception()
                if not self._initialized.is_set():
                    await asyncio.wait_for(waiter, START_TIMEOUT_S)
                await self._configure()
            if self.capabilities.get("supportsConfigurationDoneRequest"):
                try:
                    await self.request("configurationDone", {})
                except DapError as e:
                    logger.debug("configurationDone: %s", e.message)
            await asyncio.wait_for(launched, START_TIMEOUT_S)
        except asyncio.TimeoutError:
            raise DapError(504, f"The {self.adapter.name} debugger did not start the program in "
                                f"{int(START_TIMEOUT_S)} seconds.")
        finally:
            self._pending.pop(getattr(launched, "_rid", None), None)
        if self.status == "starting":
            self.status = "running"
        await self._bump()

    async def _configure(self) -> None:
        """The project's breakpoints, and no exception filters until asked."""
        for rel in list(_BREAKPOINTS.get((self.account, self.root), {})):
            try:
                await self.send_breakpoints(rel)
            except DapError as e:
                self._add_output("stderr", f"Breakpoints in {rel} were not placed: {e.message}\n")
        if self.capabilities.get("exceptionBreakpointFilters") is not None:
            try:
                await self.request("setExceptionBreakpoints", {"filters": []})
            except DapError as e:
                logger.debug("setExceptionBreakpoints: %s", e.message)

    async def send_breakpoints(self, rel: str) -> List[Dict[str, Any]]:
        items = _BREAKPOINTS.get((self.account, self.root), {}).get(rel, [])
        live = [b for b in items if b.get("enabled", True)]
        caps = self.capabilities
        sent = []
        for b in live:
            one: Dict[str, Any] = {"line": b["line"]}
            if b.get("condition") and caps.get("supportsConditionalBreakpoints", True):
                one["condition"] = b["condition"]
            if b.get("hitCondition") and caps.get("supportsHitConditionalBreakpoints", True):
                one["hitCondition"] = b["hitCondition"]
            if b.get("logMessage") and caps.get("supportsLogPoints", True):
                one["logMessage"] = b["logMessage"]
            sent.append(one)
        full = posixpath.join(self.root, rel)
        got = await self.request("setBreakpoints", {
            "source": {"path": full, "name": posixpath.basename(full)},
            "breakpoints": sent, "lines": [b["line"] for b in sent],
            "sourceModified": False})
        answers = list((got or {}).get("breakpoints") or [])
        out = []
        for i, b in enumerate(live):
            a = answers[i] if i < len(answers) and isinstance(answers[i], dict) else {}
            out.append({**b, "id": a.get("id"), "verified": bool(a.get("verified")),
                        "actual_line": a.get("line") or b["line"],
                        "message": str(a.get("message") or "")[:300]})
        out += [{**b, "verified": None} for b in items if not b.get("enabled", True)]
        self.verified[rel] = out
        return out

    # -- what the window and the agent read ----------------------------------

    def describe(self) -> Dict[str, Any]:
        return {"id": self.id, "name": self.name, "adapter": self.adapter.id,
                "adapter_name": self.adapter.name, "project": self.root,
                "status": self.status, "stopped": dict(self.stopped),
                "exit_code": self.exit_code, "why_ended": self.why_ended,
                "parent": self.parent.id if self.parent else None,
                "request": self.started_by, "seq": self.seq,
                "output_end": self.out_base + len(self.output),
                "capabilities": {k: v for k, v in self.capabilities.items()
                                 if k.startswith("supports") and isinstance(v, bool)},
                "exception_filters": [
                    {"filter": f.get("filter"), "label": f.get("label"),
                     "default": bool(f.get("default"))}
                    for f in self.capabilities.get("exceptionBreakpointFilters") or []
                    if isinstance(f, dict)],
                "started": self.started}

    def output_since(self, since: int, limit: int = OUTPUT_LINES_MAX) -> Tuple[List[Dict[str, Any]], int]:
        start = max(0, since - self.out_base)
        items = self.output[start:start + limit]
        return items, self.out_base + start + len(items)

    async def wait_change(self, after_seq: int, wait_s: float) -> None:
        if self.seq != after_seq or wait_s <= 0:
            return
        deadline = time.monotonic() + wait_s
        async with self._changed:
            while self.seq == after_seq and self.status != "ended":
                left = deadline - time.monotonic()
                if left <= 0:
                    return
                try:
                    await asyncio.wait_for(self._changed.wait(), left)
                except asyncio.TimeoutError:
                    return

    def rel(self, path: Optional[str]) -> Tuple[str, bool]:
        if not path:
            return "", False
        if path == self.root or path.startswith(self.root.rstrip("/") + "/"):
            return posixpath.relpath(path, self.root), True
        return path, False


# ── the sessions ───────────────────────────────────────────────────────────

_SESSIONS: Dict[Tuple[str, str], Session] = {}


def _live(s: Optional[Session]) -> bool:
    return bool(s is not None and s.alive and s.loop is asyncio.get_running_loop())


def _sessions_in(account: str, root: str) -> List[Session]:
    return [s for (a, _), s in _SESSIONS.items() if a == account and s.root == root and _live(s)]


async def _sweep(account: str) -> None:
    now = time.monotonic()
    for key, s in list(_SESSIONS.items()):
        if key[0] != account:
            continue
        if s.status == "ended" and now - (s.ended_at or now) > ENDED_KEEP_S:
            _SESSIONS.pop(key, None)
        elif not _live(s) and s.status != "ended":
            _SESSIONS.pop(key, None)
            await s.close(terminate=False)


def session(account: str, sid: str) -> Session:
    """The person's own session by its id; another person's is not found."""
    s = _SESSIONS.get((account, str(sid or "")))
    if s is None or (s.loop is not None and s.loop is not asyncio.get_running_loop()):
        raise DapError(404, "That debug session is not one of yours, or it has gone.")
    return s


def sessions(account: str, root: Optional[str] = None) -> List[Dict[str, Any]]:
    return [s.describe() for (a, _), s in sorted(_SESSIONS.items(), key=lambda kv: kv[1].started)
            if a == account and (root is None or s.root == root)
            and (s.loop is None or s.loop is asyncio.get_running_loop())]


async def start(client, account: str, root: str, config: Dict[str, Any], *,
                rel_file: str = "", line: int = 0, home: str = "", process: str = "",
                by: str = "person") -> Session:
    """A configuration started: its `preLaunchTask` run first (a failed build
    is said, and nothing starts), then the adapter, then the program."""
    await _sweep(account)
    live = [s for (a, _), s in _SESSIONS.items()
            if a == account and s.parent is None and _live(s) and s.status != "ended"]
    if len(live) >= MAX_PER_ACCOUNT:
        raise DapError(409, f"You already have {MAX_PER_ACCOUNT} debug sessions running. "
                            "Stop one first.")
    scope = scope_for(root, rel_file, line, home, process)
    adapter, request, args = prepare(config, scope)
    found = await _found(client, account, root)
    argv = command_for(adapter, found)
    if argv is None:
        raise DapError(404, f"The workstation has no {adapter.name}. "
                            f"{install_hint(adapter)}")
    task = config.get("preLaunchTask")
    if isinstance(task, str) and task.strip():
        ran = await run_task(client, account, root, task.strip())
        if ran["exit_code"] != 0:
            raise DapError(409, f"The task “{task}” before this configuration failed "
                                f"(exit {ran['exit_code']}): {ran['output'][-1500:]}")
    name = str(config.get("name") or adapter.name)[:200]
    s = Session(client, account, root, adapter, argv, name)
    s.started_by = request
    s.launched_by = by          # type: ignore[attr-defined]
    _SESSIONS[(account, s.id)] = s
    try:
        await s.open()
        await s.begin(request, args)
    except DapError as e:
        tail = await s._stderr_tail() if s.pid else ""
        await s.close(terminate=False)
        _SESSIONS.pop((account, s.id), None)
        if tail and tail not in e.message:
            raise DapError(e.status, f"{e.message} The debugger said: {tail}")
        raise
    except Exception:
        await s.close(terminate=False)
        _SESSIONS.pop((account, s.id), None)
        raise
    return s


async def processes(client, account: str) -> List[Dict[str, Any]]:
    """The account's own processes, newest first, for "attach to a process"."""
    got = await client.exec(account, "ps -u \"$(id -u)\" -o pid=,etimes=,args= --sort=-start_time",
                            shell="bash", timeout_s=15)
    out = []
    for line in str(got.get("stdout") or "").splitlines():
        parts = line.strip().split(None, 2)
        if len(parts) < 3 or not parts[0].isdigit():
            continue
        args = parts[2]
        if args.startswith(("ps ", "bash -c ps", "/bin/sh -c ps")):
            continue
        out.append({"pid": int(parts[0]), "seconds": int(parts[1]) if parts[1].isdigit() else 0,
                    "command": args[:300]})
        if len(out) >= 300:
            break
    return out


def install_hint(adapter: Adapter) -> str:
    return {
        "python": "Install debugpy in the project's environment (pip install debugpy).",
        "gdb": "Install gdb 14 or later (the workstation's image has it).",
        "lldb": "Install lldb (it brings lldb-dap).",
        "go": "Install Delve (go install github.com/go-delve/delve/cmd/dlv@latest).",
        "node": "Install vscode-js-debug's server as js-debug-adapter on the PATH.",
        "dotnet": "Install netcoredbg.",
    }.get(adapter.id, "")


async def stop(account: str, sid: str) -> None:
    s = session(account, sid)
    await s.close(terminate=True)
    if s.parent is not None:
        try:
            s.parent.children.remove(s)
        except ValueError:  # already gone from its parent: the end it wanted
            pass


async def stop_all(account: str) -> None:
    for key in [k for k in _SESSIONS if k[0] == account]:
        s = _SESSIONS.pop(key)
        await s.close(terminate=True)


#: Requests that set a stopped program going again.
RESUMES = frozenset({"continue", "next", "stepIn", "stepOut", "reverseContinue", "stepBack",
                     "goto", "restartFrame"})


async def ask(account: str, sid: str, command: str, arguments: Any) -> Any:
    """One request from the Code window, as DAP names it."""
    if command not in REQUESTS:
        raise DapError(400, f"“{command}” is not a request the Code window sends.")
    if arguments is not None and not isinstance(arguments, dict):
        raise DapError(400, "“arguments” is an object.")
    s = session(account, sid)
    args = dict(arguments or {})
    if command == "continue":
        args.setdefault("threadId", s.stopped.get("thread") or 0)
    if command in ("next", "stepIn", "stepOut") and "threadId" not in args:
        args["threadId"] = s.stopped.get("thread") or 0
    # A resume marks the session running BEFORE it is sent: an adapter may send
    # the next `stopped` before it answers the step (gdb does, on a loaded
    # machine), and marking it after the answer would hide that stop for good.
    resumed = command in RESUMES and s.status == "stopped"
    if resumed:
        before, stops = (s.status, s.stopped), s.stops
        s.status, s.stopped = "running", {}
        await s._bump()
    try:
        body = await s.request(command, args, timeout=60 if command == "evaluate" else REQUEST_TIMEOUT_S)
    except DapError:
        # Refused: it is still where it was, unless it has stopped again since.
        if resumed and s.stops == stops and s.status == "running":
            s.status, s.stopped = before
            await s._bump()
        raise
    if command == "stackTrace":
        for f in (body or {}).get("stackFrames") or []:
            src = f.get("source") or {}
            rel, inside = s.rel(src.get("path"))
            f["pantheon"] = {"path": rel, "inside": inside}
    return body


async def poll(account: str, sid: str, *, since: int = 0, seq: int = -1,
               wait_s: float = 0.0) -> Dict[str, Any]:
    """The session as it is, and its output from `since`; waits up to
    `wait_s` for a change after `seq`."""
    s = session(account, sid)
    if seq >= 0:
        await s.wait_change(seq, wait_s)
    items, nxt = s.output_since(since)
    return {"session": s.describe(), "output": items, "next": nxt}


async def run_to(account: str, sid: str, rel: str, line: int) -> None:
    """Run to a line: a breakpoint there for one stop, then put back as it was."""
    s = session(account, sid)
    store = _BREAKPOINTS.setdefault((account, s.root), {})
    before = [dict(b) for b in store.get(rel, [])]
    had = any(b["line"] == line for b in before)
    if not had:
        store[rel] = sorted([*before, {"line": line}], key=lambda b: b["line"])
        await s.send_breakpoints(rel)
    await ask(account, sid, "continue", {})
    if not had:
        async def restore():
            deadline = time.monotonic() + 6 * 3600
            try:
                while s.status not in ("stopped", "ended") and time.monotonic() < deadline:
                    await s.wait_change(s.seq, 60)
            finally:
                if before:
                    store[rel] = before
                else:
                    store.pop(rel, None)
                if _live(s):
                    try:
                        await s.send_breakpoints(rel)
                    except DapError as e:
                        logger.debug("breakpoints not put back: %s", e.message)
        spawn_tracked(restore())


# ── what a stop looks like, in words (the agent's view) ────────────────────

async def frames(s: Session, thread: Optional[int] = None, levels: int = 20) -> List[Dict[str, Any]]:
    tid = thread or s.stopped.get("thread") or next(iter(s.threads), None)
    if tid is None:
        got = await s.request("threads", {})
        ts = (got or {}).get("threads") or []
        tid = ts[0]["id"] if ts else 1
    got = await s.request("stackTrace", {"threadId": tid, "startFrame": 0, "levels": levels})
    out = []
    for f in (got or {}).get("stackFrames") or []:
        src = f.get("source") or {}
        rel, inside = s.rel(src.get("path"))
        out.append({"id": f.get("id"), "name": f.get("name") or "", "path": rel or src.get("name") or "",
                    "inside": inside, "line": f.get("line") or 0, "column": f.get("column") or 0})
    return out


async def variables_of(s: Session, frame_id: Any, *, depth: int = 1,
                       limit: int = 40) -> List[Dict[str, Any]]:
    """A frame's variables, scope by scope, `depth` levels into structures."""
    got = await s.request("scopes", {"frameId": frame_id})
    out = []
    for sc in (got or {}).get("scopes") or []:
        if (sc.get("expensive") and sc.get("name") not in ("Locals", "Local", "Arguments")) \
                or str(sc.get("name") or "").lower() in ("registers", "register"):
            continue
        ref = sc.get("variablesReference")
        items = await _vars(s, ref, depth, limit) if ref else []
        out.append({"scope": sc.get("name") or "", "variables": items})
    return out


async def _vars(s: Session, ref: int, depth: int, limit: int) -> List[Dict[str, Any]]:
    got = await s.request("variables", {"variablesReference": ref})
    out = []
    for v in ((got or {}).get("variables") or [])[:limit]:
        one = {"name": str(v.get("name") or ""), "value": str(v.get("value") or "")[:500],
               "type": str(v.get("type") or "")}
        child = v.get("variablesReference") or 0
        if child and depth > 1:
            one["children"] = await _vars(s, child, depth - 1, limit)
        elif child:
            one["more"] = True
        out.append(one)
    return out
