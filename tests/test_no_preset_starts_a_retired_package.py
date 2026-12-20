# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2616`. No MCP preset starts a package its publisher has retired.

**What was measured.** `npm view <package> deprecated` on 2026-12-20 for each of
the fifteen presets in `static/js/settings/mcpPresets.js`. Five answered with a
deprecation notice — the reference servers `@modelcontextprotocol/server-github`
and `-postgres` (*"Archived and unmaintained; no security guarantees"*), and
`-gdrive`, `-slack` and `-brave-search` (*"Package no longer supported"*). Two
more were alive but untouched since 2024 and April 2025 while their services
shipped their own: `mcp-linear` and `todoist-mcp-server`. A person choosing
GitHub from the list got a server with no security guarantees, and nothing said
so.

Each now starts its service's own server or the maintained successor:

* GitHub — GitHub's own (`api.githubcopilot.com/mcp/`) through `mcp-remote`,
  the token read from the environment so it is not in the process list;
* Slack — `slack-mcp-server`; Google Drive — `@piotr-agier/google-drive-mcp`;
* Brave Search — `@brave/brave-search-mcp-server`, Brave's own;
* Postgres — `@henkey/postgres-mcp-server`; Linear — `@tacticlaunch/mcp-linear`;
* Todoist — `@todoist/mcp`, Todoist's own.

Context7 joins the list: current library documentation for the Code page and
coding agents, with no key needed.

This list cannot ask the registry (CI reaches nothing, `Law 16`), so it holds
the retired names; the monthly dependency audit is where a new one is found.
"""
from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRESETS = ROOT / "static" / "js" / "settings" / "mcpPresets.js"

RETIRED = {
    "@modelcontextprotocol/server-github",
    "@modelcontextprotocol/server-postgres",
    "@modelcontextprotocol/server-gdrive",
    "@modelcontextprotocol/server-slack",
    "@modelcontextprotocol/server-brave-search",
    "@doist/todoist-ai",          # renamed to @todoist/mcp
    "mcp-linear",                 # untouched since 2024
    "todoist-mcp-server",         # untouched since April 2025
}


def _presets():
    out = subprocess.run(
        ["node", "--input-type=module", "-e",
         f"const m = await import({json.dumps(PRESETS.as_uri())});"
         "console.log(JSON.stringify(m.MCP_PRESETS));"],
        capture_output=True, text=True, check=True, timeout=60)
    return json.loads(out.stdout)


def _package(preset) -> str:
    """The npm package npx starts: `-p <pkg>` when given, else the first
    argument that is not a flag. Any `@version` is dropped."""
    args = preset["args"]
    for flag in ("-p", "--package"):
        if flag in args:
            spec = args[args.index(flag) + 1]
            break
    else:
        spec = next(a for a in args if not a.startswith("-"))
    m = re.match(r"^(@[^/@]+/[^@]+|[^@]+)", spec)
    return m.group(1)


def test_no_preset_starts_a_retired_package():
    for preset in _presets():
        pkg = _package(preset)
        assert pkg not in RETIRED, f"{preset['name']} starts {pkg}, which its publisher retired"


def test_no_preset_floats_on_latest():
    for preset in _presets():
        assert not any(a.endswith("@latest") for a in preset["args"]), preset["name"]


def test_the_github_token_never_reaches_the_process_list():
    github = next(p for p in _presets() if p["name"] == "GitHub")
    assert github["env"] == {"GITHUB_PERSONAL_ACCESS_TOKEN": ""}
    header = github["args"][github["args"].index("--header") + 1]
    assert header == "Authorization:Bearer ${GITHUB_PERSONAL_ACCESS_TOKEN}", (
        "mcp-remote fills the placeholder from the environment; a literal token "
        "here would be readable by every user on the machine")
    assert "--no-oauth" in github["args"], "a 401 must not open a browser on a server"


def test_context7_is_offered_and_needs_nothing_filled_in():
    ctx = next(p for p in _presets() if p["name"].startswith("Context7"))
    assert ctx["args"] == ["-y", "@upstash/context7-mcp"]
    assert ctx["env"] == {}
