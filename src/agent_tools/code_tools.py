# SPDX-License-Identifier: AGPL-3.0-or-later
"""The agent's `code` tool (`code-ide` P20, `B2434`).

The Code page from a chat: the person's projects, opening one (the person's
Code page follows the agent there, `src/code_focus.py`), a folder's files,
search, the changes that wait for the person's review, the language servers'
problems, and the project's tests, found, run and read back. Reading, editing
and running commands stay with the chat's own file and shell tools, which
already work in the same workstation and put every change up for review.

One tool with an `action`, like `lsp` and `git`, so a model that calls tools
natively sees one schema and a model that writes a fenced block learns one
shape (`src/tool_parsing.py`). Every action is `src/code_drive.py`'s, which
the Code page's MCP server (`routes/mcp_code_routes.py`) runs too.
"""
from __future__ import annotations

from typing import Any, Dict, Optional


def command_line(content: Any) -> str:
    from src.code_drive import command_line as line
    return line(content)


async def run_code(content: Any, *, owner: Optional[str], station_workspace: Optional[str] = None,
                   session_id: Optional[str] = None, agent: Optional[str] = None) -> Dict[str, Any]:
    """One `code` call for `owner`. A tool result."""
    from src import code_drive as D
    try:
        args = D.parse(content, allowed=D.AGENT_ACTIONS)
        got = await D.act(owner, args, agent=agent, session_id=session_id,
                          workspace=station_workspace)
    except D.DriveError as e:
        return {"error": f"code: {e.message}", "exit_code": 1}
    return {"output": got["text"], "exit_code": 0}


class CodeTool:
    """The registry's handler: the dispatcher calls `run_code` by name with the
    turn's owner and workspace; this answers a call that reaches it another
    way, with the owner in `ctx`."""

    async def execute(self, content: str, ctx: Optional[dict] = None) -> Dict[str, Any]:
        return await run_code(content, owner=(ctx or {}).get("owner"))
