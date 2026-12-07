# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner's Keystone run in Code (2026-12-07).

An Apollo goal lead in a Code project, Build mode, Until done on. The turn's
tools were "read_file, grep, glob, ls, get_workspace, todowrite,
manage_memory, computer, ask_user, update_plan, use_skill" while the
workspace rules told it to change files with `apply_patch` and `write_file`,
so it planned to type whole files into the workstation's desktop terminal
through `computer` ("Still no bash"). A short "keep going" turn in a project
was offered only the reading file tools. A turn in a project works through
the project's own file and shell tools, which Code checkpoints and shows."""
from __future__ import annotations

import asyncio

import pytest

WORK = {"write_file", "edit_file", "apply_patch", "bash"}


@pytest.fixture
def loop(monkeypatch):
    import src.agent_loop as al
    monkeypatch.setattr(al, "get_setting", lambda key, default=None: default, raising=False)
    monkeypatch.setattr(al, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(al, "estimate_tokens", lambda *a, **k: 10, raising=False)
    monkeypatch.setattr(al, "blocked_tools_for_owner", lambda owner: set(), raising=False)
    offered = []

    async def model(*args, **kwargs):
        offered.append({t["function"]["name"] for t in (kwargs.get("tools") or [])})
        yield 'data: {"delta": "On it."}\n\n'
        yield "data: [DONE]\n\n"

    monkeypatch.setattr(al, "stream_llm_with_fallback", model, raising=False)
    return al, offered


def _offered(al, offered, folder, **kw):
    async def go():
        gen = al.stream_agent_loop(
            "http://127.0.0.1:1234/v1", "qwen4-35b",
            [{"role": "user", "content": "continue"}],
            max_rounds=1, relevant_tools=None, owner="admin", workspace=str(folder), **kw,
        )
        return "".join([c async for c in gen])
    asyncio.run(go())
    assert offered, "the turn never reached the model"
    return offered[-1]


def test_a_keep_going_turn_in_a_project_can_write_and_run(loop, tmp_path):
    al, offered = loop
    assert WORK <= _offered(al, offered, tmp_path)


def test_plan_mode_still_only_reads(loop, tmp_path):
    al, offered = loop
    tools = _offered(al, offered, tmp_path, plan_mode=True)
    assert not (WORK - {"bash"}) & tools
    assert {"read_file", "grep"} <= tools


def test_a_steps_own_list_still_decides(loop, tmp_path):
    from src.tool_policy import ToolPolicy
    al, offered = loop
    tools = _offered(al, offered, tmp_path,
                     tool_policy=ToolPolicy(allowed_tools=frozenset({"read_file", "edit_file"})))
    assert "edit_file" in tools
    assert not {"bash", "write_file", "apply_patch"} & tools


def test_the_rules_say_how_and_drop_what_the_turn_lacks():
    import src.agent_loop as al
    rules = al._workspace_coding_rules("/proj")
    assert "- Run commands with `bash` in this folder" in rules
    assert "- Use `computer` only to look at the running result" in rules
    kept = al.prune_rules_to_available_tools(rules, {"read_file", "grep"})
    assert "with `bash`" not in kept and "Use `computer`" not in kept
