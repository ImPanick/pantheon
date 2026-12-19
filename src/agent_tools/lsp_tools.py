# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agent's `lsp` tool (`code-ide` P6, `B2325`).

The project's own language servers, asked by the agent: where a name is
defined, every place it is used, what its type is, the file's or the project's
symbols, what implements an interface, who calls a function and what it calls,
and the errors a file has now. The same servers, run once per project and
language (`src/code_lsp.py`), that underline the Code window's editor — so the
agent is told what the person sees.

It only reads. A rename or a fix the agent wants is made with its own file
tools, under their own approvals; nothing here writes a file.

Positions are as an editor shows them: `line` and `column` from 1.
"""
from __future__ import annotations

import json
import logging
import posixpath
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

#: What the agent may ask (a subset of `code_lsp.ACTIONS`: the reading ones).
ACTIONS = ("definition", "references", "hover", "symbols", "workspace_symbols",
           "implementation", "type_definition", "incoming_calls", "outgoing_calls",
           "supertypes", "subtypes", "diagnostics")
_ALIASES = {"def": "definition", "goto_definition": "definition", "go_to_definition": "definition",
            "refs": "references", "find_references": "references", "usages": "references",
            "type": "hover", "info": "hover", "document_symbols": "symbols", "outline": "symbols",
            "search_symbols": "workspace_symbols", "find_symbol": "workspace_symbols",
            "implementations": "implementation", "callers": "incoming_calls",
            "callees": "outgoing_calls", "call_hierarchy": "incoming_calls",
            "parents": "supertypes", "base_classes": "supertypes", "extends": "supertypes",
            "children": "subtypes", "subclasses": "subtypes", "type_hierarchy": "supertypes",
            "errors": "diagnostics", "problems": "diagnostics"}
#: Actions that need a place in the file.
_AT = {"definition", "references", "hover", "implementation", "type_definition",
       "incoming_calls", "outgoing_calls", "supertypes", "subtypes"}
#: The most locations shown with their line's text.
SHOWN = 60


def parse_args(content: Any) -> Tuple[Dict[str, Any], Optional[str]]:
    if isinstance(content, dict):
        raw: Any = dict(content)
    else:
        text = str(content or "").strip()
        if not text.startswith("{"):
            return {}, ('`lsp` arguments are a JSON object, such as {"action": "definition", '
                        '"path": "src/app.py", "line": 12, "column": 8}.')
        try:
            raw = json.loads(text)
        except ValueError:
            return {}, "`lsp` arguments are a JSON object."
    if not isinstance(raw, dict):
        return {}, "`lsp` arguments are a JSON object."
    action = str(raw.get("action") or "").strip().lower().replace("-", "_").replace(" ", "_")
    action = _ALIASES.get(action, action)
    if action not in ACTIONS:
        return {}, f"“{raw.get('action')}” is not an `lsp` action. It is one of {', '.join(ACTIONS)}."
    args: Dict[str, Any] = {"action": action}
    path = raw.get("path") or raw.get("file")
    if action == "workspace_symbols":
        q = raw.get("query") if raw.get("query") is not None else raw.get("name")
        if not isinstance(q, str) or not q.strip() or len(q) > 200:
            return {}, "workspace_symbols needs “query”: the name, or part of it, to find."
        args["query"] = q.strip()
        if path is None:
            path = ""
    if not isinstance(path, str) or (not path.strip() and action != "workspace_symbols"):
        return {}, f"{action} needs “path”: the file, from the project's folder."
    args["path"] = path.strip()
    if action in _AT:
        for k in ("line", "column"):
            v = raw.get(k, raw.get("col") if k == "column" else None)
            if isinstance(v, bool) or not isinstance(v, (int, str)) or not str(v).strip().isdigit() \
                    or int(v) < 1:
                return {}, f"{action} needs “line” and “column”, counted from 1, at the name."
            args[k] = int(v)
    return args, None


def command_line(content: Any) -> str:
    args, problem = parse_args(content)
    if problem:
        return str(content or "").strip()[:200]
    at = f":{args['line']}:{args['column']}" if "line" in args else ""
    what = f" {args['query']}" if args.get("query") else ""
    return f"{args['action']} {args.get('path') or ''}{at}{what}".strip()


def _inside(root: str, rel: str) -> Optional[str]:
    from src.agent_tools.workstation_tools import _sensitive
    text = rel.replace("\\", "/")
    full = posixpath.normpath(text if text.startswith("/") else posixpath.join(root, text))
    if full != root and not full.startswith(root.rstrip("/") + "/"):
        return None
    if _sensitive(full):
        return None
    return full


async def _lines(client, account: str, root: str, paths: List[str]) -> Dict[str, List[str]]:
    """Each file's lines, to show a location's text beside it."""
    out: Dict[str, List[str]] = {}
    for p in list(dict.fromkeys(paths))[:20]:
        full = p if p.startswith("/") else posixpath.join(root, p)
        try:
            got = await client.read(account, full, max_bytes=4_000_000)
            out[p] = got["data"].decode("utf-8", "replace").split("\n")
        except Exception:  # noqa: BLE001 — a location is still said without its text
            out[p] = []
    return out


def _at(texts: Dict[str, List[str]], loc: Dict[str, Any]) -> str:
    from src.code_lsp import to_columns
    lines = texts.get(loc["path"]) or []
    start = (loc.get("range") or {}).get("start") or {}
    line, col = to_columns("\n".join(lines), start) if lines else (
        int(start.get("line") or 0) + 1, int(start.get("character") or 0) + 1)
    where = f"{loc['path']}:{line}:{col}" + ("" if loc.get("inside", True) else " (outside the project)")
    row = lines[line - 1].strip() if 0 < line <= len(lines) else ""
    return f"{where}  {row[:200]}" if row else where


async def run_lsp(content: Any, *, owner: Optional[str],
                  station_workspace: Optional[str] = None) -> Dict[str, Any]:
    """One `lsp` question for `owner`, about their workspace. A tool result."""
    from src import code_lsp as L
    from src.agent_tools.workstation_tools import station_folder, vet_workspace
    from src.workstation_access import routes_tools, sync_config, workstation_for
    from src.workstation_client import WorkstationError

    args, problem = parse_args(content)
    if problem:
        return {"error": problem, "exit_code": 1}
    if not routes_tools(owner):
        return {"error": "lsp: the language servers run in your workstation, and your work does "
                         "not run there. An admin turns the workstation on.", "exit_code": 1}
    try:
        client, account = workstation_for(owner)
        daemon = await sync_config(client)
        folder, said = station_folder(owner, account, station_workspace, daemon)
        root = await vet_workspace(owner, folder) if folder else None
    except WorkstationError as e:
        return e.as_result()
    if root is None:
        return {"error": "lsp: pick a project for this chat first (a folder in your workstation); "
                         "the language servers answer about one project." + (f" {said}" if said else ""),
                "exit_code": 1}
    path = args.get("path") or ""
    full = _inside(root, path) if path else None
    if path and full is None:
        return {"error": f"lsp: {path} is not a file in this project.", "exit_code": 1}
    rel = posixpath.relpath(full, root) if full else ""
    text: Optional[str] = None
    position = None
    try:
        if full:
            text = (await client.read(account, full, max_bytes=L.DOC_MAX * 4))["data"].decode("utf-8", "replace")
        if "line" in args and text is not None:
            position = L.from_columns(text, args["line"], args["column"])
        if args["action"] == "workspace_symbols" and not rel:
            rel = await _any_file(client, account, root)
            if not rel:
                return {"error": "lsp: no file in this project has a language server to ask.",
                        "exit_code": 1}
        got = await L.ask(client, account, root, rel, args["action"], text=text, position=position,
                          query=args.get("query", ""), wait_s=4.0)
    except L.LspError as e:
        return {"error": f"lsp: {e.message}", "exit_code": 1}
    except WorkstationError as e:
        return e.as_result()
    return {"output": await _say(client, account, root, rel, text or "", args, got), "exit_code": 0,
            "server": got.get("server")}


async def _any_file(client, account: str, root: str) -> str:
    """A file in the project one of the found servers reads: the workspace
    symbol search goes to that file's server."""
    from src import code_lsp as L
    try:
        got = await client.search(account, {"action": "files", "path": root, "max_results": 2000})
    except Exception:  # noqa: BLE001
        return ""
    found = await L._found(client, account, root)
    for f in got.get("files") or []:
        hit = L.server_for(f)
        if hit and any(c[0] in found for c in hit[0].commands):
            return f
    return ""


async def _say(client, account: str, root: str, rel: str, text: str,
               args: Dict[str, Any], got: Dict[str, Any]) -> str:
    from src.code_lsp import to_columns
    action = args["action"]
    server = got.get("server") or "language server"
    if action == "diagnostics":
        items = got.get("diagnostics") or []
        if not items:
            return f"{server}: no problems in {rel}."
        rows = []
        for d in items[:100]:
            line, col = to_columns(text, (d.get("range") or {}).get("start") or {})
            rows.append(f"{rel}:{line}:{col} {d['severity']}: {' '.join(d['message'].split())[:300]}"
                        + (f" ({d['source']})" if d.get("source") else ""))
        more = len(items) - len(rows)
        return "\n".join(rows + ([f"…and {more} more."] if more > 0 else []))
    if action == "hover":
        md = (got.get("markdown") or "").strip()
        return md or f"{server} has nothing to say about that place."
    if action in ("symbols", "workspace_symbols"):
        syms = got.get("symbols") or []
        if not syms:
            return f"{server} found no symbols."
        texts = await _lines(client, account, root, [s["path"] for s in syms if s.get("path")])
        rows = []
        for s in syms[:200]:
            if s.get("path"):
                where = _at(texts, s).split("  ")[0]
            else:
                line, col = to_columns(text, (s.get("range") or {}).get("start") or {})
                where = f"{rel}:{line}:{col}"
            rows.append(f"{'  ' * int(s.get('depth') or 0)}{s['kind']} {s['name']}  {where}")
        more = len(syms) - len(rows)
        return "\n".join(rows + ([f"…and {more} more."] if more > 0 else []))
    if action in ("incoming_calls", "outgoing_calls"):
        calls = got.get("calls") or []
        if not calls:
            return f"{server} found no {'callers' if action == 'incoming_calls' else 'calls'}."
        texts = await _lines(client, account, root, [c["path"] for c in calls])
        return "\n".join(f"{c['kind']} {c['name']}  {_at(texts, c)}" for c in calls[:SHOWN])
    if action in ("supertypes", "subtypes"):
        types = got.get("types") or []
        if not types:
            return f"{server} found no {action} for that type."
        texts = await _lines(client, account, root, [t["path"] for t in types])
        return "\n".join(f"{t['kind']} {t['name']}  {_at(texts, t)}" for t in types[:SHOWN])
    locs = got.get("locations") or []
    if not locs:
        return f"{server} found nothing for that ({action.replace('_', ' ')})."
    texts = await _lines(client, account, root, [loc["path"] for loc in locs[:SHOWN]])
    rows = [_at(texts, loc) for loc in locs[:SHOWN]]
    more = len(locs) - len(rows)
    head = f"{len(locs)} place(s):" if action == "references" else ""
    return "\n".join(([head] if head else []) + rows + ([f"…and {more} more."] if more > 0 else []))


class LspTool:
    """The registry's handler: the dispatcher calls `run_lsp` by name with the
    turn's owner and workspace; this answers a call that reaches it another
    way, with the owner in `ctx`."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        return await run_lsp(content, owner=(ctx or {}).get("owner"))
