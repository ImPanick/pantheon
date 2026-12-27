# SPDX-License-Identifier: AGPL-3.0-or-later
"""A check-in is written from its owner's own accounts and nobody else's.

What a check-in reads is kept three minutes so tasks that fire together share
one read. Two people on one feed server share its address and nothing more. And
the tool servers an admin connected are on the instance's accounts, so a check-in
reads them only for a person whose own agent may, and never a switched-off tool.

The real check-in through the real cache; the feed, the tool server and the
model are stand-ins.
"""
import asyncio
from types import SimpleNamespace

import pytest

import src.agent_loop as agent_loop
import src.task_scheduler as ts


class _Answer:
    status_code = 200

    def __init__(self, who):
        self.who = who

    def json(self):
        return {"entries": [{"title": f"an item of {self.who}", "url": "u", "feed": {"title": "f"}}]}


class _Servers:
    _tools = {"gm": [{"name": "list_emails"}]}
    _connections = {"gm": {"status": "connected"}}

    def is_builtin(self, _id):
        return False

    async def call_tool(self, name, args):
        return {"exit_code": 0, "stdout": "mail in the instance's mailbox"}


@pytest.fixture
def written(monkeypatch):
    ts._shared_cache.clear()
    asked = []
    off = {}

    async def request(method, url, *, client=None, headers=None, **kw):
        asked.append(headers["X-Auth-Token"])
        return _Answer(headers["X-Auth-Token"].removeprefix("key-"))

    keys = {"rowan": "key-rowan", "sam": "key-sam", "kim": "key-shared", "lee": "key-shared"}
    monkeypatch.setattr("src.integrations.server_integrations_for", lambda owner: [
        {"enabled": True, "preset": "miniflux", "base_url": "https://rss.example.org",
         "api_key": keys[owner], "auth_type": "header"}])
    monkeypatch.setattr(ts.paced_http, "request", request)

    async def notes(*a, **k):
        return {"results": "none"}
    monkeypatch.setattr("src.tool_implementations.do_manage_notes", notes)
    monkeypatch.setattr("src.tool_utils.get_mcp_manager", lambda: _Servers())
    monkeypatch.setattr("src.mcp_manager.load_disabled_map", lambda: off)
    monkeypatch.setattr(ts, "_resolve_task_timezone", lambda db, t: None)
    monkeypatch.setattr(ts, "_checkin_calendar_events", lambda *a: [])
    # `rowan` administers this instance; nobody else does.
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner",
                        lambda owner: set() if owner == "rowan" else {"manage_mcp"})
    seen = {}

    async def loop(self, endpoint_url, model, task, session_id, **kw):
        seen[task.owner] = "\n".join(m["content"] for m in kw.get("context_msgs") or ())
        return "ok"
    monkeypatch.setattr(ts.TaskScheduler, "_run_agent_loop", loop)

    async def go(*owners):
        s = ts.TaskScheduler(None)
        for owner in owners:
            task = SimpleNamespace(owner=owner, prompt="brief me", id=owner, name=owner)
            await s._execute_checkin(task, None, None, "sess", "http://e", "m")
    return SimpleNamespace(run=lambda *o: asyncio.run(go(*o)), seen=seen, asked=asked, off=off)


def test_two_people_on_one_feed_server_each_read_their_own(written):
    written.run("rowan", "sam", "rowan")
    assert "an item of rowan" in written.seen["rowan"]
    assert "an item of sam" in written.seen["sam"]
    assert "an item of rowan" not in written.seen["sam"]
    assert written.asked == ["key-rowan", "key-sam"], "the same account is still read once"


def test_two_people_on_one_shared_account_share_one_read(written):
    written.run("kim", "lee")
    assert written.asked == ["key-shared"]


def test_a_tool_server_is_read_for_the_people_whose_agent_may(written):
    written.run("rowan", "sam")
    assert "mail in the instance's mailbox" in written.seen["rowan"]
    assert "mail in the instance's mailbox" not in written.seen["sam"]


def test_a_switched_off_tool_is_not_read(written):
    written.off["gm"] = {"list_emails"}
    written.run("rowan")
    assert "mail in the instance's mailbox" not in written.seen["rowan"]
