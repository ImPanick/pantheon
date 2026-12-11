# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P31 (`B2523`): an agent can see a project's stale build and test
output with the `code` tool's `cleanup` action, but never remove it. Removing
stays the person's, ticked in the Code page's clean-up dialog."""
from __future__ import annotations

import asyncio
from pathlib import Path

from routes import mcp_code_routes as M
from src import code_drive as D

REPO = Path(__file__).resolve().parents[1]


def _place():
    return D.Place("alice", object(), "alice", "/home/alice", ["/home/alice/projects"],
                   "/home/alice/projects/site")


def test_cleanup_is_a_read_the_agent_may_make():
    assert "cleanup" in D.READ_ACTIONS and "cleanup" in D.AGENT_ACTIONS
    for alias in ("clean", "clean_up", "stale", "build_output"):
        assert D.parse({"action": alias}, allowed=D.AGENT_ACTIONS)["action"] == "cleanup"


def test_it_lists_with_sizes_and_says_nothing_was_removed(monkeypatch):
    from src import code_cleanup as CC
    seen = {}

    async def scan(client, account, root):
        seen["root"] = root
        return {"items": [
            {"path": "dist", "kind": "build", "files": 12, "bytes": 3 * 1024 * 1024, "ticked": True},
            {"path": "node_modules", "kind": "deps", "files": 9000, "bytes": 200 * 1024 * 1024,
             "ticked": False}],
            "files": 9012, "bytes": 203 * 1024 * 1024}

    async def remove(*a, **k):
        raise AssertionError("the agent's action must never remove anything")

    monkeypatch.setattr(CC, "scan", scan)
    for name in ("remove", "clean", "delete"):
        if hasattr(CC, name):
            monkeypatch.setattr(CC, name, remove)
    got = asyncio.run(D._cleanup(_place(), {}))
    assert seen["root"] == "/home/alice/projects/site"
    text = got["text"]
    assert "dist  (build, 12 files, 3.0 MB)" in text
    assert "node_modules" in text and "not ticked" in text
    assert "Nothing was removed" in text and "ask them" in text
    assert "Clean up build and test output" in text


def test_an_empty_project_says_so(monkeypatch):
    from src import code_cleanup as CC

    async def scan(*a):
        return {"items": [], "files": 0, "bytes": 0}
    monkeypatch.setattr(CC, "scan", scan)
    assert asyncio.run(D._cleanup(_place(), {}))["text"].startswith("No stale build")


def test_every_registry_of_the_code_tool_knows_it():
    from src import tool_capabilities, tool_schemas
    from src.agent_loop import TOOL_SECTIONS
    schema = next(s for s in tool_schemas.FUNCTION_TOOL_SCHEMAS
                  if s.get("function", s).get("name") == "code")
    fn = schema.get("function", schema)
    assert "cleanup" in fn["parameters"]["properties"]["action"]["enum"]
    assert "removes nothing" in fn["description"]
    assert "cleanup" in str(TOOL_SECTIONS["code"])
    caps = (REPO / "src" / "tool_capabilities.py").read_text(encoding="utf-8")
    assert '"cleanup")' in caps
    assert tool_capabilities is not None
    spec = [s for s in M._SPEC if s[1] == "cleanup"]
    assert spec and spec[0][0] == "code_cleanup" and spec[0][-1] is False  # read-only


def test_the_person_reaches_it_from_the_palette_too():
    win = (REPO / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")
    cmds = win[win.index("function _commands() {"):]
    cmds = cmds[:cmds.index("].map(([label, keys, fn])")]
    assert "['Clean up build and test output', '', () => _cleanUp()]" in cmds
