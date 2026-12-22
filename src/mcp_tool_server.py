# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B621`. Where Pantheon's own MCP servers meet the SDK's server API — once.

The four built-in servers under `mcp_servers/` and the workstation relay
(`src/workstation_mcp.py`'s `build_relay`) each registered two functions with
mcp 1.x's decorators, `@server.list_tools()` and `@server.call_tool()`. mcp 2.x
removed both: `mcp.server.lowlevel.Server` takes `on_list_tools=` and
`on_call_tool=` handlers of `(ctx, params)` in its constructor, and every one
of the five died at import with `'Server' object has no attribute
'list_tools'` — in a fresh process as well as under pytest, which is the exact
condition `src/builtin_mcp.py` spawns them under.

The servers keep their two functions exactly as they were — `list_tools()`
returning `Tool`s and `call_tool(name, arguments)` returning content — because
those are what a test, `.pantheon/check-mcp-schemas.py` and `src/agents/evals.py`
call directly. What changed is only how they are handed to the SDK, and that is
this module.

**Three things the v1 decorator did that the v2 handler does not**, kept here
because each one is behaviour a caller could see:

1. **Input validation.** v1 checked `arguments` against the tool's
   `inputSchema` (jsonschema) before the tool ran and answered
   ``Input validation error: …`` as an error result. A v2 low-level server
   calls the handler with whatever arrived. ``validate_input=False`` is the
   relay's opt-out, as it was (`D-2026-09-27-02`: the server in the workstation
   enforces its own schema).
2. **A raised exception is an error result, not a protocol error.** v1 caught
   whatever the tool raised and answered ``isError`` with ``str(exc)``, which
   `McpManager.call_tool` hands the model as the tool's own words. Without it a
   v2 server answers a JSON-RPC error, and the client raises instead.
3. **A list of content is a result.** v1 wrapped a returned list in a
   `CallToolResult`; a v2 handler must return one.

And one the SDK stopped doing (`B2668`):

5. **A failure to list tools reaches the client in its own words.** mcp 2.3
   sent a handler's exception text on the wire; 2.4.0 answers every exception
   that is not an `MCPError` with "Internal server error", so the relay's
   *"The workstation is switched off. An admin turns it on in Settings →
   Workstation."* and its refusal of code changed after an admin registered it
   reached the person as those three words. `tools/list` raises an
   `MCPError` carrying ``str(exc)``, which is what 2.3 sent.

And one neither did (`B1992`):

4. **A returned text that starts ``Error:`` is an error result.** The
   built-in servers say a failure in words and return it as content
   (``Error: to, subject, and body are required``), which `McpManager` read as
   a success: stdout, exit code 0, so the tool card and a task's delivery log
   said the mail went. Only a returned list is read this way; a whole
   `CallToolResult` a tool builds, as the relay does with a workstation
   server's answer, is taken as it says, and a third-party server never meets
   this module.

The tool definitions are cached from the last `tools/list`, and a call for a
name not in the cache lists once more first — v1's `_get_cached_tool_definition`.
"""

from __future__ import annotations

import re
from typing import Any, Awaitable, Callable, Dict, Iterable, List

#: (4) above: how a built-in server words a failure it returns as content.
_SAYS_ERROR = re.compile(r"\s*Error:")


def _error_result(text: str):
    import mcp.types as types
    return types.CallToolResult(content=[types.TextContent(type="text", text=text)],
                                is_error=True)


def tool_server(
    name: str,
    list_tools: Callable[[], Awaitable[List[Any]]],
    call_tool: Callable[[str, Dict[str, Any]], Awaitable[Any]],
    *,
    validate_input: bool = True,
    version: str = "",
):
    """An SDK `Server` named *name* that serves *list_tools* and *call_tool*.

    *list_tools* returns `mcp.types.Tool`s; *call_tool* returns an iterable of
    content blocks or a whole `CallToolResult`, as v1's decorator accepted.
    """
    import jsonschema
    import mcp.types as types
    from mcp.server.lowlevel import Server
    from mcp.shared.exceptions import MCPError

    cache: Dict[str, Any] = {}

    async def _listed() -> List[Any]:
        tools = list(await list_tools())
        cache.clear()
        cache.update({tool.name: tool for tool in tools})
        return tools

    async def _on_list_tools(ctx, params) -> "types.ListToolsResult":
        try:
            return types.ListToolsResult(tools=await _listed())
        except MCPError:
            raise
        except Exception as exc:   # (5) above: the failure's own words, not "Internal server error"
            raise MCPError(types.INTERNAL_ERROR, str(exc)) from exc

    async def _on_call_tool(ctx, params) -> "types.CallToolResult":
        tool_name = params.name
        arguments = params.arguments or {}
        try:
            if validate_input:
                if tool_name not in cache:
                    await _listed()
                tool = cache.get(tool_name)
                if tool is not None:
                    try:
                        jsonschema.validate(instance=arguments, schema=tool.input_schema)
                    except jsonschema.ValidationError as exc:
                        return _error_result(f"Input validation error: {exc.message}")
            results = await call_tool(tool_name, arguments)
            if isinstance(results, types.CallToolResult):
                return results
            content = _content(results)
            return types.CallToolResult(content=content, is_error=_says_error(content))
        except Exception as exc:   # (2) above: the tool's failure, in its own words
            return _error_result(str(exc))

    return Server(name, version=version, on_list_tools=_on_list_tools,
                  on_call_tool=_on_call_tool)


def _content(results: Any) -> List[Any]:
    """(3) above. v1 took any iterable of content blocks; a bare string is
    iterable too, and is not one."""
    if isinstance(results, (str, bytes, dict)) or not isinstance(results, Iterable):
        raise TypeError(f"Unexpected return type from tool: {type(results).__name__}")
    return list(results)


def _says_error(content: List[Any]) -> bool:
    """(4) above, `B1992`: the first block is text that starts ``Error:``."""
    import mcp.types as types
    first = content[0] if content else None
    return isinstance(first, types.TextContent) and bool(_SAYS_ERROR.match(first.text or ""))


async def serve_stdio(server) -> None:
    """Serve *server* over this process's stdin and stdout until the client
    closes them — the one way `McpManager` starts a built-in server."""
    from mcp.server.stdio import stdio_server
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


__all__ = ["serve_stdio", "tool_server"]
