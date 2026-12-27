# SPDX-License-Identifier: AGPL-3.0-or-later
"""A tool server's label tells its account, and never a value that is a secret.

Two copies of one MCP server are told apart by the account each is for, which
is read from the variables an admin gave it and written into every tool
description, so it reaches whichever model answers. A variable that only
mentions a user or an account in its name, and holds a credential, is not an
account's name.

Asked of the real manager, over the real descriptions and schemas it hands on.
"""
import asyncio
import sys

import pytest

from src.mcp_manager import McpManager, identity_from_env

pytest.importorskip("mcp.server.mcpserver")

_SERVER = '''
from mcp.server.mcpserver import MCPServer
app = MCPServer("probe")

@app.tool()
def ping() -> str:
    """Ping."""
    return "pong"

app.run()
'''


@pytest.mark.parametrize("env, said", [
    ({"EMAIL_ADDRESS": "rowan@example.test", "IMAP_HOST": "imap.example.test"}, "rowan@example.test"),
    ({"GITHUB_USER": "rowan", "ORG_ACCOUNT": "Example Org"}, "rowan, Example Org"),
    ({"GITHUB_USER_TOKEN": "a-token", "STORAGE_ACCOUNT_KEY": "a-key==", "USER_PASS": "a-pass",
      "DB_USER_PWD": "a-pwd", "SERVICE_ACCOUNT_CREDENTIALS": "x"}, ""),
    ({"USER_DATABASE": "postgres://me:word@db/x", "ACCOUNT_JSON": '{"private": 1}'}, ""),
    ({}, ""), (None, ""),
])
def test_only_an_accounts_name_is_taken(env, said):
    assert identity_from_env(env) == said


def test_what_the_model_reads_holds_the_account_and_not_the_credential(tmp_path):
    script = tmp_path / "server.py"
    script.write_text(_SERVER, encoding="utf-8")

    async def go():
        m = McpManager()
        try:
            assert await m.connect_server(
                server_id="gh1", name="GitHub", transport="stdio", command=sys.executable,
                args=[str(script)], env={"GITHUB_USER": "rowan", "GITHUB_USER_TOKEN": "a-token-value"})
            return (str(m.get_all_openai_schemas({})) + m.get_tool_descriptions_for_prompt({})
                    + str(m.get_server_status("gh1")))
        finally:
            await m.disconnect_all()
    said = asyncio.run(go())
    assert "GitHub (rowan)" in said
    assert "a-token-value" not in said
