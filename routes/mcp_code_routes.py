# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P20 (`B2434`). The Code page as an MCP server, for any model
outside Pantheon.

`POST /api/mcp/code` speaks MCP's Streamable HTTP transport: one JSON-RPC
message a request, answered as JSON. LM Studio, Claude Desktop, Cursor, VS
Code, Zed or a script point at it with the person's own API token
(`Authorization: Bearer pan_…`, made in Settings → API tokens with the
`code_ide` profile), and get the tools in `TOOLS`: the person's projects, the
files, search, the review list, problems, tests and, with `code:write`, edits,
commands and accepting or denying a change. A client that only starts a
program uses `scripts/pantheon_mcp_bridge.py`, which carries the same messages
over stdio.

Each tool is one action of `src/code_drive.py`, run as the token's owner in
their own workstation; nothing here reaches another person's. Pantheon's own
folders are refused there as everywhere (`src/system_paths.py`).
"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, Response

#: The newest MCP revision first; an older one a client asks for is answered in it.
PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
SERVER_NAME = "pantheon-code"
BODY_MAX = 2_000_000

_PROJECT = {"type": "string", "description": "The project: its name in your projects folder, "
                                             "or its path. Leave out after `code_open`."}
_PATH = {"type": "string", "description": "A path from the project's folder."}

#: `(tool, action, title, description, properties, required, writes)`.
_SPEC = (
    ("code_projects", "projects", "List projects",
     "Your projects: the folders in your workstation's projects folder.", {}, [], False),
    ("code_open", "open", "Open a project",
     "Open a project. Your Code page in Pantheon follows it (or offers to switch). "
     "Answers with its top folder.", {"path": {**_PATH, "description": "A file to show."}},
     ["project"], False),
    ("code_tree", "tree", "List a folder",
     "The files and folders in a folder of the project.",
     {"path": _PATH, "recursive": {"type": "boolean"}}, [], False),
    ("code_read", "read", "Read a file", "A file's text.", {"path": _PATH}, ["path"], False),
    ("code_search", "search", "Search the project",
     "Find text in the project's files: path, line and the line's text.",
     {"query": {"type": "string"}, "path": _PATH, "regex": {"type": "boolean"},
      "case": {"type": "boolean", "description": "true: match case exactly."}}, ["query"], False),
    ("code_pending", "pending", "Changes waiting for review",
     "Files an agent changed that wait for the person to accept or deny.", {}, [], False),
    ("code_problems", "problems", "Problems",
     "The language servers' errors and warnings in the project now.", {}, [], False),
    ("code_tests", "tests", "List tests", "The project's tests, with the ids to run them by.",
     {}, [], False),
    ("code_test_results", "test_results", "Last test results",
     "The last test run's results in this project.", {}, [], False),
    # `code-ide` P31 (`B2523`): it only lists; the person removes, in the Code page.
    ("code_cleanup", "cleanup", "Stale build output",
     "The project's stale build and test output (dist, coverage, caches, node_modules), with "
     "file counts and sizes. Nothing is removed: the person ticks what goes in the Code page.",
     {}, [], False),
    ("code_write", "write", "Write a file",
     "Write a whole file. The change waits for review in the person's Code page.",
     {"path": _PATH, "text": {"type": "string", "description": "The whole file."}},
     ["path", "text"], True),
    ("code_edit", "edit", "Edit a file",
     "Replace text that appears once in a file. The change waits for review.",
     {"path": _PATH, "old": {"type": "string"}, "new": {"type": "string"}},
     ["path", "old", "new"], True),
    ("code_run", "run", "Run a command",
     "Run a shell command in the project's folder in your workstation.",
     {"command": {"type": "string"}}, ["command"], True),
    ("code_run_tests", "run_tests", "Run tests",
     "Run tests by id (from code_tests), by file, or all of them.",
     {"ids": {"type": "array", "items": {"type": "string"}},
      "files": {"type": "array", "items": {"type": "string"}}}, [], True),
    ("code_accept", "accept", "Accept changes",
     "Accept pending changes as the files are now: the files named, or all.",
     {"paths": {"type": "array", "items": {"type": "string"}}}, [], True),
    ("code_deny", "deny", "Deny a change",
     "Deny a pending change in a file with a reason. Nothing in the file changes; the reason "
     "goes back to the agent that wrote it.",
     {"path": _PATH, "reason": {"type": "string"},
      "lines": {"type": "object", "properties": {"from": {"type": "integer"},
                                                 "to": {"type": "integer"}}}},
     ["path", "reason", "lines"], True),
)


def tools(writes: bool) -> List[Dict[str, Any]]:
    out = []
    for name, _action, title, desc, props, required, w in _SPEC:
        if w and not writes:
            continue
        out.append({
            "name": name, "title": title, "description": desc,
            "inputSchema": {"type": "object", "properties": {"project": _PROJECT, **props},
                            "required": list(required), "additionalProperties": False},
            "annotations": {"title": title, "readOnlyHint": not w,
                            "destructiveHint": name in ("code_write", "code_edit", "code_run"),
                            "openWorldHint": False},
        })
    return out


ACTION_OF = {name: action for name, action, *_ in _SPEC}
WRITES = {name for name, *_, w in _SPEC if w}

INSTRUCTIONS = (
    "Pantheon's Code page, in your own workstation. Start with code_projects, then code_open "
    "a project (the person's Code page follows). Read with code_tree, code_read and "
    "code_search; check with code_problems and code_tests. Changes made with code_write or "
    "code_edit wait for the person's review in the Code page.")


def _error(id_: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "error": {"code": code, "message": message}}


def _result(id_: Any, result: Dict[str, Any]) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": id_, "result": result}


def _same_origin(request: Request) -> bool:
    """MCP asks a server to check `Origin`, so a web page can't drive it
    through a person's browser. No `Origin` (every desktop client) passes."""
    origin = request.headers.get("origin")
    if not origin:
        return True
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or "").split(",")[0]
    return urlsplit(origin).netloc.lower() == host.strip().lower()


def _who(request: Request) -> tuple:
    """`(owner, may_write)`: the token's owner with `code:read`, or a person
    signed in to Pantheon in this browser."""
    from src.auth_helpers import require_api_token_scope
    owner = require_api_token_scope(request, "code:read")
    if getattr(request.state, "api_token", False):
        writes = "code:write" in set(getattr(request.state, "api_token_scopes", []) or [])
    else:
        writes = True
    if not owner:
        raise HTTPException(401, "Sign in, or send your API token.")
    return owner, writes


async def handle(message: Any, owner: str, writes: bool) -> Optional[Dict[str, Any]]:
    """One JSON-RPC message: the answer, or None for a notification."""
    from src import code_drive as D
    if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
        return _error(None, -32600, "A JSON-RPC 2.0 message is an object with jsonrpc \"2.0\".")
    method = message.get("method")
    id_ = message.get("id")
    if "id" not in message:
        return None   # notifications/initialized, cancelled… nothing to answer
    params = message.get("params") or {}
    if method == "initialize":
        asked = str(params.get("protocolVersion") or "")
        version = asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0]
        from src.constants import APP_VERSION
        return _result(id_, {"protocolVersion": version,
                             "capabilities": {"tools": {"listChanged": False}},
                             "serverInfo": {"name": SERVER_NAME, "title": "Pantheon Code",
                                            "version": APP_VERSION},
                             "instructions": INSTRUCTIONS})
    if method == "ping":
        return _result(id_, {})
    if method == "tools/list":
        return _result(id_, {"tools": tools(writes)})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        if name not in ACTION_OF or not isinstance(args, dict):
            return _error(id_, -32602, f"No tool named {name}.")
        if name in WRITES and not writes:
            return _result(id_, {"content": [{"type": "text", "text":
                           f"{name} needs a token with code:write."}], "isError": True})
        try:
            got = await D.act(owner, {**args, "action": ACTION_OF[name]}, by="mcp")
        except D.DriveError as e:
            return _result(id_, {"content": [{"type": "text", "text": e.message}], "isError": True})
        return _result(id_, {"content": [{"type": "text", "text": got["text"]}],
                             "structuredContent": _plain(got.get("data")), "isError": False})
    return _error(id_, -32601, f"{method} is not a method this server answers.")


def _plain(data: Any) -> Dict[str, Any]:
    if not isinstance(data, dict):
        return {"result": data}
    return json.loads(json.dumps(data, default=str))


def setup_mcp_code_routes() -> APIRouter:
    router = APIRouter(prefix="/api/mcp", tags=["mcp"])

    @router.post("/code")
    async def mcp_code(request: Request):
        if not _same_origin(request):
            raise HTTPException(403, "This MCP server answers its own pages and desktop clients.")
        owner, writes = _who(request)
        raw = await request.body()
        if len(raw) > BODY_MAX:
            raise HTTPException(413, "One MCP message is at most 2 MB.")
        try:
            message = json.loads(raw or b"null")
        except ValueError:
            return JSONResponse(_error(None, -32700, "That is not JSON."), status_code=400)
        if isinstance(message, list):
            answers = [a for a in [await handle(m, owner, writes) for m in message] if a]
            return JSONResponse(answers) if answers else Response(status_code=202)
        answer = await handle(message, owner, writes)
        if answer is None:
            return Response(status_code=202)
        return JSONResponse(answer)

    @router.get("/code")
    async def mcp_code_stream(request: Request):
        """No server-sent stream: every answer comes back on its POST."""
        return Response(status_code=405, headers={"Allow": "POST"})

    return router
