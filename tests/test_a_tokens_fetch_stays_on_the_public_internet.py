# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2474` — a run driven by an API token never reaches the LAN.

`B70` caps a token's run at the non-admin tool list, because a token is a
credential its admin hands to someone else. The LAN grant inside `web_fetch`
(`outbound_fetch.lan_reach_for`, `B1459`) asked only whether the OWNER may use
the workstation, and a token's owner is the admin who minted it, so a token
could read `http://192.168.1.1/` through the admin's grant. The dispatcher now
marks a token's tool calls, and no grant opens inside one.
"""

from __future__ import annotations

import asyncio

import src.outbound_fetch as of


def _lan_open_for_everyone(monkeypatch):
    monkeypatch.setattr(of, "_lan_reach_on", lambda: True)
    monkeypatch.setattr(of, "may_reach_lan", lambda owner: True)


def test_no_grant_opens_inside_a_token_run(monkeypatch):
    _lan_open_for_everyone(monkeypatch)
    mark = of.mark_token_run(True)
    try:
        with of.lan_reach_for("boss") as allowed:
            assert allowed is False and of.lan_allowed() is False
    finally:
        of.unmark_token_run(mark)
    # The same person in their own browser keeps the grant they were given.
    with of.lan_reach_for("boss") as allowed:
        assert allowed is True and of.lan_allowed() is True
    assert of.in_token_run() is False


def test_a_tokens_web_fetch_of_a_lan_address_gets_no_grant(monkeypatch):
    import src.search.content as content
    from src.agent_tools.web_tools import WebFetchTool
    _lan_open_for_everyone(monkeypatch)
    seen = {}

    def fake_fetch(url, timeout=10, max_bytes=None):
        seen[url] = of.lan_allowed()
        return {"content": "router page", "title": "Router"}

    monkeypatch.setattr(content, "fetch_webpage_content", fake_fetch)

    async def fetch(url, *, token):
        mark = of.mark_token_run(token)
        try:
            return await WebFetchTool().execute(url, {"owner": "boss"})
        finally:
            of.unmark_token_run(mark)

    async def both():
        await fetch("http://192.168.1.1/", token=True)
        await fetch("http://192.168.1.2/", token=False)

    asyncio.run(both())
    assert seen == {"http://192.168.1.1/": False, "http://192.168.1.2/": True}


def test_the_dispatcher_marks_a_tokens_call_and_only_for_that_call(monkeypatch):
    import src.tool_execution as tool_execution
    from src.agent_tools import ToolBlock
    from src.tool_capabilities import ToolRunSecurityContext

    marked = []

    async def impl(block, **kwargs):
        marked.append((block.content, of.in_token_run()))
        return "ok", {"output": "ok", "exit_code": 0}

    monkeypatch.setattr(tool_execution, "_execute_tool_block_impl", impl)

    async def run():
        await tool_execution.execute_tool_block(
            ToolBlock("web_fetch", "token"), owner="boss",
            security_context=ToolRunSecurityContext(delegated_credential=True))
        await tool_execution.execute_tool_block(
            ToolBlock("web_fetch", "person"), owner="boss",
            security_context=ToolRunSecurityContext())
        await tool_execution.execute_tool_block(
            ToolBlock("web_fetch", "internal"), owner="boss",
            security_context=tool_execution.NO_TOOL_SECURITY_CONTEXT)
        return of.in_token_run()

    after = asyncio.run(run())
    assert marked == [("token", True), ("person", False), ("internal", False)]
    assert after is False, "the mark outlived the call"
