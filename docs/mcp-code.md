<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# The Code page from any model (MCP)

Pantheon's Code page is an MCP server. Any model that can use MCP tools, local
or in the cloud, can work in your projects through it: LM Studio, Claude
Desktop, Cursor, VS Code, Zed, or your own script. It works as you, in your own
workstation, and every change it makes waits for your review in the Code page,
exactly as a change from Pantheon's own agents does.

Inside Pantheon every chat model already has the same reach through the `code`
tool: a model that calls tools natively gets its schema, and one that does not
writes the same call in a fenced block.

## 1. Make a token

An admin makes it in Settings → API tokens → API token: give it a name and tick
`code:read` and `code:write` (or ask for the `code_ide` profile through the
API). `code:read` lists and opens your projects, reads and searches files, and
reads problems, tests and the review list; `code:write` adds edits, commands,
test runs and accepting or denying a change. A token with only `code:read` sees
only the reading tools. The token works as the person who made it.

Keep it in your environment, for example in PowerShell:

```powershell
$env:PANTHEON_URL = "http://pantheon.local:8000"
$env:PANTHEON_TOKEN = "pan_…"   # the token, shown once
```

## 2. Point your client at it

The address is `http://<your Pantheon>/api/mcp/code`, MCP's Streamable HTTP
transport, with `Authorization: Bearer <token>`.

**LM Studio** (`mcp.json`, Program → Install → Edit mcp.json):

```json
{
  "mcpServers": {
    "pantheon-code": {
      "url": "http://pantheon.local:8000/api/mcp/code",
      "headers": { "Authorization": "Bearer pan_…" }
    }
  }
}
```

**Cursor** (`~/.cursor/mcp.json`) and **VS Code** (`.vscode/mcp.json`, with
`"type": "http"`) take the same `url` and `headers`.

**Claude Desktop** and any client that only starts programs use the bridge,
which needs nothing but Python 3:

```json
{
  "mcpServers": {
    "pantheon-code": {
      "command": "python",
      "args": ["C:\\path\\to\\pantheon\\scripts\\pantheon_mcp_bridge.py",
               "--url", "http://pantheon.local:8000"],
      "env": { "PANTHEON_TOKEN": "pan_…" }
    }
  }
}
```

## 3. The tools

| Tool | Does | Scope |
| --- | --- | --- |
| `code_projects` | your projects | read |
| `code_open` | open one; your Code page follows | read |
| `code_tree`, `code_read`, `code_search` | folders, files, find in files | read |
| `code_pending` | changes waiting for your review | read |
| `code_problems` | the language servers' errors and warnings | read |
| `code_tests`, `code_test_results` | the project's tests, the last run | read |
| `code_cleanup` | stale build and test output with sizes; removes nothing, the person ticks what goes in the Code page | read |
| `code_write`, `code_edit` | change a file (waits for review) | write |
| `code_run`, `code_run_tests` | a command or the tests, in the project | write |
| `code_accept`, `code_deny` | settle a review | write |

Pantheon's own folders (its program, and the state it keeps for you) are never
a project and every tool refuses them.

## 4. Check it

```powershell
$body = '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
Invoke-RestMethod -Method Post -Uri "$env:PANTHEON_URL/api/mcp/code" `
  -Headers @{ Authorization = "Bearer $env:PANTHEON_TOKEN" } `
  -ContentType "application/json" -Body $body
```
