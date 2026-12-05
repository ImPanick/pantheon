# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agent's `debug` tool (`code-ide` P7, `B2327`).

The agent runs the program under its debugger instead of guessing from logs:
it sets breakpoints, starts a configuration (the project's `launch.json`, or
the file in front with the adapter for its language), steps, reads the stack
and a frame's variables, evaluates an expression where the program stopped,
and stops it. The session is the one the Code window shows (`src/code_dap.py`):
the person watches the agent's run stop in their editor, and a breakpoint
either of them sets holds for both.

Starting a program, stepping it and evaluating in it run code as the person,
in their workstation, so this tool is classed and asked about as `bash` is
(`src/tool_capabilities.py`), and goes with the Shell switch.

Every answer says where the program is now: stopped at a file and line with
that line's text and the frame's variables, still running, or ended with its
exit code and the end of its output.
"""
from __future__ import annotations

import asyncio
import json
import posixpath
from typing import Any, Dict, List, Optional, Tuple

ACTIONS = ("start", "break", "clear", "breakpoints", "continue", "step_over", "step_in",
           "step_out", "pause", "run_to", "stack", "variables", "evaluate", "output",
           "status", "stop", "configs")
_ALIASES = {"launch": "start", "run": "start", "debug": "start", "breakpoint": "break",
            "set_breakpoint": "break", "add_breakpoint": "break", "remove_breakpoint": "clear",
            "clear_breakpoint": "clear", "list_breakpoints": "breakpoints", "next": "step_over",
            "over": "step_over", "step": "step_over", "into": "step_in", "out": "step_out",
            "cont": "continue", "resume": "continue", "go": "continue", "backtrace": "stack",
            "bt": "stack", "frames": "stack", "locals": "variables", "vars": "variables",
            "eval": "evaluate", "print": "evaluate", "inspect": "evaluate", "kill": "stop",
            "terminate": "stop", "quit": "stop", "state": "status", "configurations": "configs",
            "run_to_line": "run_to", "run_to_cursor": "run_to"}
#: The longest an answer waits for the program to stop or end after it moves.
WAIT_MAX_S = 120
WAIT_DEFAULT_S = 30


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        text = str(content or "").strip()
        if not text.startswith("{"):
            return {}, ('`debug` arguments are a JSON object, such as {"action": "break", '
                        '"path": "app.py", "line": 12}.')
        try:
            raw = json.loads(text)
        except ValueError:
            return {}, "`debug` arguments are a JSON object."
    if not isinstance(raw, dict):
        return {}, "`debug` arguments are a JSON object."
    action = str(raw.get("action") or "").strip().lower().replace("-", "_").replace(" ", "_")
    action = _ALIASES.get(action, action)
    if action not in ACTIONS:
        return {}, f"“{raw.get('action')}” is not a `debug` action. It is one of {', '.join(ACTIONS)}."
    args: Dict[str, Any] = {"action": action}
    if action in ("break", "clear", "run_to"):
        path = raw.get("path") or raw.get("file")
        line = raw.get("line")
        if not isinstance(path, str) or not path.strip():
            return {}, f"{action} needs “path”: the file, from the project's folder."
        if action != "clear" or line is not None:
            if isinstance(line, bool) or not isinstance(line, (int, str)) \
                    or not str(line).strip().isdigit() or int(line) < 1:
                return {}, f"{action} needs “line”, counted from 1."
            args["line"] = int(line)
        args["path"] = path.strip()
        for k in ("condition", "hit_condition", "log"):
            v = raw.get(k)
            if v is not None:
                if not isinstance(v, str) or len(v) > 2000:
                    return {}, f"“{k}” is text."
                args[k] = v
    if action == "start":
        cfg = raw.get("config") if raw.get("config") is not None else raw.get("configuration")
        if cfg is not None and not isinstance(cfg, (str, dict)):
            return {}, "“config” is a configuration's name, or a configuration object."
        if cfg is not None:
            args["config"] = cfg
        for k in ("path", "file", "program", "module"):
            if isinstance(raw.get(k), str) and raw.get(k).strip():
                args["file" if k == "path" else k] = raw[k].strip()
        a = raw.get("args")
        if a is not None:
            if not isinstance(a, list) or not all(isinstance(x, str) for x in a) or len(a) > 200:
                return {}, "“args” is a list of words."
            args["args"] = a
        if raw.get("stop_at_entry") is True:
            args["stop_at_entry"] = True
    if action == "evaluate":
        e = raw.get("expression") if raw.get("expression") is not None else raw.get("expr")
        if not isinstance(e, str) or not e.strip() or len(e) > 4000:
            return {}, "evaluate needs “expression”."
        args["expression"] = e
    for k in ("frame", "depth", "thread"):
        v = raw.get(k)
        if v is not None:
            if isinstance(v, bool) or not str(v).strip().isdigit():
                return {}, f"“{k}” is a number."
            args[k] = int(v)
    if raw.get("session") is not None:
        if not isinstance(raw["session"], str) or len(raw["session"]) > 64:
            return {}, "“session” is a debug session's id."
        args["session"] = raw["session"]
    w = raw.get("wait")
    if w is not None:
        if isinstance(w, bool) or not str(w).strip().isdigit():
            return {}, "“wait” is seconds."
        args["wait"] = min(int(w), WAIT_MAX_S)
    return args, None


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    if problem:
        return str(content or "").strip()[:200]
    bits = [args["action"]]
    if args.get("path"):
        bits.append(f"{args['path']}:{args.get('line', '')}".rstrip(":"))
    if isinstance(args.get("config"), str):
        bits.append(args["config"])
    for k in ("file", "program", "module", "expression"):
        if args.get(k):
            bits.append(str(args[k])[:120])
    return " ".join(bits)


def _inside(root: str, rel: str) -> Optional[str]:
    from src.agent_tools.workstation_tools import _sensitive
    text = rel.replace("\\", "/")
    full = posixpath.normpath(text if text.startswith("/") else posixpath.join(root, text))
    if full != root and not full.startswith(root.rstrip("/") + "/"):
        return None
    if _sensitive(full):
        return None
    return posixpath.relpath(full, root) if full != root else ""


async def _wait_settled(s, wait_s: float) -> None:
    """Until the program stops or ends, or `wait_s` passes."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + wait_s
    while s.status not in ("stopped", "ended"):
        left = deadline - loop.time()
        if left <= 0:
            return
        await s.wait_change(s.seq, min(left, 5))


async def _where(client, account: str, s, *, frame: int = 0, depth: int = 1,
                 thread: Optional[int] = None) -> str:
    """Where the program is, in words, with the frame's variables."""
    from src import code_dap as D
    head = f"Session {s.id} ({s.name}, {s.adapter.name}): "
    if s.status == "ended":
        tail = "".join(o["text"] for o in s.output[-40:])[-2000:]
        code = f" with exit code {s.exit_code}" if s.exit_code is not None else ""
        why = f" {s.why_ended}" if s.why_ended else ""
        return head + f"the program ended{code}.{why}" + (f"\nOutput (end):\n{tail}" if tail.strip() else "")
    if s.status != "stopped":
        return head + "running. Use status with wait, pause, or stop."
    try:
        fs = await D.frames(s, thread or s.stopped.get("thread"))
    except D.DapError as e:
        return head + f"stopped ({s.stopped.get('reason')}), but the stack could not be read: {e.message}"
    if not fs:
        return head + f"stopped ({s.stopped.get('reason')}), with no frames."
    idx = min(frame, len(fs) - 1)
    f = fs[idx]
    why = s.stopped.get("reason") or "stopped"
    extra = s.stopped.get("text") or s.stopped.get("description") or ""
    lines = [head + f"stopped ({why}{': ' + extra if extra and extra != why else ''}) at "
             f"{f['path']}:{f['line']} in {f['name']}" + ("" if f["inside"] else " (outside the project)")]
    row = await _source_line(client, account, s.root, f) if f["path"] else ""
    if row:
        lines.append(f"  {f['line']:>5}│ {row}")
    lines.append("Stack:")
    for i, g in enumerate(fs[:12]):
        lines.append(f"  #{i} {g['name']}  {g['path']}:{g['line']}" + (" ←" if i == idx else ""))
    if len(fs) > 12:
        lines.append(f"  …{len(fs) - 12} more")
    try:
        scopes = await D.variables_of(s, f["id"], depth=max(1, min(depth, 3)))
    except D.DapError as e:
        scopes = []
        lines.append(f"Variables could not be read: {e.message}")
    for sc in scopes:
        if not sc["variables"]:
            continue
        lines.append(f"{sc['scope']}:")
        lines += _var_lines(sc["variables"], 1)
    return "\n".join(lines)


def _var_lines(items: List[Dict[str, Any]], indent: int) -> List[str]:
    out = []
    for v in items:
        t = f" ({v['type']})" if v.get("type") else ""
        out.append(f"{'  ' * indent}{v['name']} = {v['value']}{t}" + (" …" if v.get("more") else ""))
        if v.get("children"):
            out += _var_lines(v["children"], indent + 1)
    return out


async def _source_line(client, account: str, root: str, f: Dict[str, Any]) -> str:
    full = f["path"] if f["path"].startswith("/") else posixpath.join(root, f["path"])
    try:
        got = await client.read(account, full, max_bytes=4_000_000)
    except Exception:  # noqa: BLE001 — the place is still said without its text
        return ""
    rows = got["data"].decode("utf-8", "replace").split("\n")
    return rows[f["line"] - 1].rstrip()[:200] if 0 < f["line"] <= len(rows) else ""


def _pick(account: str, root: str, sid: Optional[str]):
    """The session named, or the newest one in this project still alive."""
    from src import code_dap as D
    if sid:
        return D.session(account, sid)
    mine = [s for (a, _), s in D._SESSIONS.items() if a == account and s.root == root]
    if not mine:
        raise D.DapError(404, "No debug session is running in this project. Start one first.")
    mine.sort(key=lambda s: (s.status != "ended", s.status == "stopped", s.started))
    return mine[-1]


async def _start_config(client, account: str, root: str, args: Dict[str, Any]) -> Dict[str, Any]:
    """The configuration to start: one of the project's by name, an object the
    agent wrote, or the default for the file named."""
    from src import code_dap as D
    cfg = args.get("config")
    if isinstance(cfg, dict):
        return dict(cfg)
    listed = (await D.configs(client, account, root))["configs"]
    if isinstance(cfg, str):
        hit = next((c for c in listed if c["name"].lower() == cfg.lower()), None) \
            or next((c for c in listed if cfg.lower() in c["name"].lower()), None)
        if hit is None:
            names = "; ".join(c["name"] for c in listed) or "none"
            raise D.DapError(404, f"No configuration is called “{cfg}”. There are: {names}.")
        return dict(hit["config"])
    target = args.get("file") or args.get("program") or ""
    module = args.get("module")
    ext = posixpath.splitext(target)[1].lower()
    if module or ext == ".py":
        c = {"type": "debugpy", "request": "launch", "cwd": "${workspaceFolder}",
             "console": "internalConsole", "justMyCode": False, "args": args.get("args") or []}
        if module:
            c["module"] = module
        else:
            c["program"] = "${file}"
        return c
    if ext in (".js", ".mjs", ".cjs", ".ts"):
        return {"type": "node", "request": "launch", "program": "${file}",
                "args": args.get("args") or []}
    if ext == ".go":
        return {"type": "go", "request": "launch", "mode": "debug", "program": "${fileDirname}",
                "args": args.get("args") or []}
    if target:
        found = await D._found(client, account, root)
        kind = "gdb" if D.command_for(D._BY_ID["gdb"], found) else "lldb"
        c = {"type": kind, "request": "launch", "program": "${file}",
             "args": args.get("args") or [], "cwd": "${workspaceFolder}"}
        if args.get("stop_at_entry"):
            c["stopAtEntry"] = True
        return c
    if listed:
        own = [c for c in listed if c["source"] == "launch.json" and c["found"]]
        if len(own) == 1:
            return dict(own[0]["config"])
    names = "; ".join(c["name"] for c in listed) or "none"
    raise D.DapError(400, "start needs a “config” (by name, or an object as in launch.json), or "
                          f"the “file” or “program” to debug. Configurations here: {names}.")


async def run_debug(content: Any, *, owner: Optional[str], station_workspace: Optional[str] = None,
                    session_id: Optional[str] = None) -> Dict[str, Any]:
    """One `debug` call for `owner`, in their workspace. A tool result."""
    from src import code_dap as D
    from src.agent_tools.workstation_tools import _home_path, station_folder, vet_workspace
    from src.workstation_access import routes_tools, sync_config, workstation_for
    from src.workstation_client import WorkstationError

    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    if not routes_tools(owner):
        return {"error": "debug: programs are debugged in your workstation, and your work does "
                         "not run there. An admin turns the workstation on.", "exit_code": 1}
    try:
        client, account = workstation_for(owner)
        daemon = await sync_config(client)
        folder, said = station_folder(owner, account, station_workspace, daemon)
        root = await vet_workspace(owner, folder) if folder else None
    except WorkstationError as e:
        return e.as_result()
    if root is None:
        return {"error": "debug: pick a project for this chat first (a folder in your workstation)."
                         + (f" {said}" if said else ""), "exit_code": 1}
    action = args["action"]
    wait = float(args.get("wait", WAIT_DEFAULT_S))
    try:
        if action == "configs":
            got = await D.configs(client, account, root)
            rows = [f"{c['name']}  ({c['source']}, {c['adapter'] or 'unknown debugger'}"
                    + ("" if c["found"] else ", not installed") + ")" for c in got["configs"]]
            text = "\n".join(rows) or "No configurations, and no debugger found in the workstation."
            if got.get("problem"):
                text += f"\n{got['problem']}"
            return {"output": text, "exit_code": 0}
        if action in ("break", "clear"):
            rel = _inside(root, args["path"])
            if rel is None or not rel:
                return {"error": f"debug: {args['path']} is not a file in this project.",
                        "exit_code": 1}
            have = D.breakpoints(account, root).get(rel, [])
            if action == "clear":
                keep = [] if "line" not in args else [b for b in have if b["line"] != args["line"]]
            else:
                one: Dict[str, Any] = {"line": args["line"]}
                if args.get("condition"):
                    one["condition"] = args["condition"]
                if args.get("hit_condition"):
                    one["hitCondition"] = args["hit_condition"]
                if args.get("log"):
                    one["logMessage"] = args["log"]
                keep = [b for b in have if b["line"] != args["line"]] + [one]
            got = await D.set_breakpoints(account, root, rel, keep)
            rows = [f"{rel}:{b['line']}" + (f" if {b['condition']}" if b.get("condition") else "")
                    + (f" log {b['logMessage']!r}" if b.get("logMessage") else "")
                    + ("" if b.get("verified") is None else
                       " (placed)" if b.get("verified") else
                       f" (not placed{': ' + b['message'] if b.get('message') else ''})")
                    for b in got["breakpoints"]]
            return {"output": (f"Breakpoints in {rel}:\n" + "\n".join(rows)) if rows
                    else f"No breakpoints in {rel}.", "exit_code": 0}
        if action == "breakpoints":
            files = D.breakpoints_state(account, root)
            rows = [f"{rel}:{b['line']}" + (f" if {b['condition']}" if b.get("condition") else "")
                    for rel, items in sorted(files.items()) for b in items]
            return {"output": "\n".join(rows) or "No breakpoints in this project.", "exit_code": 0}
        if action == "start":
            rel = ""
            target = args.get("file") or args.get("program") or ""
            if target:
                rel = _inside(root, target)
                if rel is None:
                    return {"error": f"debug: {target} is not in this project.", "exit_code": 1}
            config = await _start_config(client, account, root, args)
            config.setdefault("name", f"Agent: {rel or config.get('module') or config.get('program') or 'debug'}")
            home = await _home_path(client, account)
            s = await D.start(client, account, root, config, rel_file=rel or "", home=home, by="agent")
            await _wait_settled(s, wait)
            return {"output": await _where(client, account, s, depth=args.get("depth", 1)),
                    "exit_code": 0, "session": s.id}
        s = _pick(account, root, args.get("session"))
        if action in ("continue", "step_over", "step_in", "step_out"):
            if s.status != "stopped":
                return {"output": await _where(client, account, s), "exit_code": 0}
            cmd = {"continue": "continue", "step_over": "next", "step_in": "stepIn",
                   "step_out": "stepOut"}[action]
            await D.ask(account, s.id, cmd, {"threadId": args.get("thread") or s.stopped.get("thread") or 0})
            await _wait_settled(s, wait)
        elif action == "run_to":
            rel = _inside(root, args["path"])
            if not rel:
                return {"error": f"debug: {args['path']} is not a file in this project.", "exit_code": 1}
            await D.run_to(account, s.id, rel, args["line"])
            await _wait_settled(s, wait)
        elif action == "pause":
            if s.status == "running":
                await D.ask(account, s.id, "pause", {"threadId": args.get("thread") or
                                                     next(iter(s.threads), 1)})
                await _wait_settled(s, 10)
        elif action == "status":
            await _wait_settled(s, float(args.get("wait", 0)))
        elif action == "stop":
            await D.stop(account, s.id)
            return {"output": f"Session {s.id} ({s.name}) stopped.", "exit_code": 0}
        elif action == "output":
            text = "".join(o["text"] for o in s.output)[-8000:]
            return {"output": text or "No output yet.", "exit_code": 0}
        elif action == "evaluate":
            if s.status != "stopped":
                return {"error": "debug: evaluate works where the program stopped; it is "
                                 f"{s.status}.", "exit_code": 1}
            fs = await D.frames(s, args.get("thread"))
            fid = fs[min(args.get("frame", 0), len(fs) - 1)]["id"] if fs else None
            body = await D.ask(account, s.id, "evaluate",
                               {"expression": args["expression"], "frameId": fid, "context": "watch"})
            out = str((body or {}).get("result") or "")
            typ = (body or {}).get("type")
            return {"output": f"{args['expression']} = {out[:8000]}" + (f" ({typ})" if typ else ""),
                    "exit_code": 0}
        return {"output": await _where(client, account, s, frame=args.get("frame", 0),
                                       depth=args.get("depth", 1), thread=args.get("thread")),
                "exit_code": 0, "session": s.id}
    except D.DapError as e:
        return {"error": f"debug: {e.message}", "exit_code": 1}
    except WorkstationError as e:
        return e.as_result()


class DebugTool:
    """The registry's handler: the dispatcher calls `run_debug` by name with
    the turn's owner and workspace; this answers a call that reaches it another
    way, with the owner in `ctx`."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        return await run_debug(content, owner=(ctx or {}).get("owner"))
