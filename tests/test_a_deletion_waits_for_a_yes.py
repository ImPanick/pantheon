# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2952`. What deletes or overwrites waits for a yes, whatever the chat has read.

A chat is told *"a step that deletes or overwrites something still asks"*, in
Manual and in Auto. Held here to every tool that deletes, whether or not the
chat has read anything from outside, and to nothing else.
"""

import asyncio
import json

import pytest

import src.agent_loop as agent_loop
from src.tool_capabilities import (
    StopCondition,
    ToolRunSecurityContext,
    TrustRung,
    authored_call_context,
    stop_conditions,
)
from src.workflow_slots import RenderedCall

DELETES = [
    ("bash", "rm -rf /srv/data"),
    ("bash", "cd /srv && find . -name '*.log' -delete"),
    ("python", "import shutil; shutil.rmtree('/srv/data')"),
    ("host_shell", json.dumps({"command": "rm -rf /srv/data"})),
    ("manage_memory", json.dumps({"action": "delete", "id": "m1"})),
    ("manage_calendar", json.dumps({"action": "delete_event", "uid": "u1"})),
    ("mcp__email__delete_email", json.dumps({"uid": "4"})),
    ("api_call", json.dumps({"integration": "nas", "method": "DELETE", "path": "/api/share/1"})),
    ("api_call", "DELETE /api/share/1"),
    ("api_call", "nas\nDELETE /api/share/1"),
    ("app_api", json.dumps({"body": {"action": "call", "method": "DELETE", "path": "/api/x/1"}})),
    ("app_api", json.dumps({"method": "POST", "path": "/api/sessions/bulk%2Ddelete"})),
    ("bash", "docker run --rm -v /srv/data:/d alpine rm -rf /d"),
    ("bash", "docker compose exec -T web rm -rf /a"),
    ("bash", "docker compose down --volumes=true"),
    ("bash", "ip netns exec blue rm -rf /srv"),
    ("bash", "curl -s -X DELETE https://nas.lan/api/share/1"),
    ("bash", "aws ec2 terminate-instances --instance-ids i-1"),
    ("bash", "gh repo delete ada/app --yes"),
]
RUNS = [
    ("bash", "ls -la && npm test"),
    ("host_shell", json.dumps({"command": "df -h"})),
    ("manage_memory", json.dumps({"action": "add", "text": "x"})),
    ("api_call", json.dumps({"integration": "nas", "method": "GET", "path": "/api/share/1"})),
    ("read_file", json.dumps({"path": "a.txt"})),
    ("app_api", json.dumps({"method": "POST", "path": "/api/model/download"})),
    ("bash", "docker run -d -v /srv/wiki:/data wiki"),
    ("bash", "docker run --rm alpine rm -rf /tmp/x"),
    ("bash", "docker compose down --volumes=false && docker compose run web npm test"),
    ("bash", "gh pr create --title delete"),
    ("bash", "curl https://nas.lan/DELETE"),
]


@pytest.mark.parametrize("auto", [False, True], ids=["manual", "auto"])
@pytest.mark.parametrize("tool, content", DELETES)
def test_a_deletion_asks_in_a_chat_that_has_read_nothing(tool, content, auto):
    run = ToolRunSecurityContext(auto_approved=auto)
    decision = run.decision_for(tool, content)
    assert not decision.allowed
    assert "deletes or overwrites" in decision.reason
    # And the card it puts up can be answered.
    assert run.asks_for(tool, content)


@pytest.mark.parametrize("tool, content", RUNS)
def test_and_nothing_else_does(tool, content):
    run = ToolRunSecurityContext()
    assert run.decision_for(tool, content).allowed and not run.asks_for(tool, content)


def test_a_connected_tool_that_says_it_deletes_is_taken_at_its_word(monkeypatch):
    import src.mcp_manager as mm
    from src.tool_utils import get_mcp_manager, set_mcp_manager
    manager = mm.McpManager()
    manager._tools = {"box": [{"name": "drop", "annotations": {"destructiveHint": True}},
                              {"name": "put", "annotations": {}}]}
    said, before = {}, get_mcp_manager()
    monkeypatch.setattr(mm, "load_tool_overrides", lambda *_a: {"box": said})
    set_mcp_manager(manager)
    try:
        run = ToolRunSecurityContext()
        assert not run.decision_for("mcp__box__drop", "{}").allowed and run.asks_for("mcp__box__drop", "{}")
        assert run.decision_for("mcp__box__put", "{}").allowed, "nobody said, so it is as it was"
        said["drop"] = {"read_only": True}
        assert run.decision_for("mcp__box__drop", "{}").allowed, "the operator knows better"
    finally:
        set_mcp_manager(before)


def test_no_rung_may_drop_it():
    for rung in TrustRung:
        assert StopCondition.BEFORE_DELETING in stop_conditions(rung)


def test_a_yes_already_given_is_not_asked_for_again():
    """The person allowed the rest of the chat, hired the agent to delete, or
    wrote the step out themselves."""
    tool, content = DELETES[0]
    for run in (ToolRunSecurityContext(approval_gate_bypassed=True),
                ToolRunSecurityContext(hire_allow_effects=frozenset({"destructive"})),
                authored_call_context(RenderedCall("tool", tool, content, (), ()), rung=TrustRung.GATE_ON_UNTRUSTED, run_id="r")):
        assert run.decision_for(tool, content).allowed


def test_the_agent_stops_with_a_card_and_the_command_does_not_run(monkeypatch):
    ran = []

    async def model(*_a, **_k):
        yield f"data: {json.dumps({'delta': '```bash' + chr(10) + 'rm -rf /srv/data' + chr(10) + '```'})}\n\n"
        yield "data: [DONE]\n\n"

    async def execute(block, *_a, **_k):
        ran.append(block.content)
        return block.tool_type, {"output": "ok", "exit_code": 0}
    monkeypatch.setattr(agent_loop, "get_setting", lambda key, default=None: default, raising=False)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: set(), raising=False)
    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", model, raising=False)
    monkeypatch.setattr(agent_loop, "execute_tool_block", execute, raising=False)

    async def turn():
        return [c async for c in agent_loop.stream_agent_loop(
            "http://local.test/v1", "small-local-model", [{"role": "user", "content": "free some space"}],
            max_rounds=2, relevant_tools={"bash"}, session_id="s", owner="ada")]
    events = [json.loads(c[6:]) for c in asyncio.run(turn()) if c.startswith("data: {")]
    cards = [e["ask_user"] for e in events if (e.get("ask_user") or {}).get("kind") == "tool_approval"]
    assert len(cards) == 1 and ran == []
