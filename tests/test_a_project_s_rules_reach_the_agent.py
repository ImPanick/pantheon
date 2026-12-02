# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2324` (`code-ide` P5) — a project's AGENTS.md / CLAUDE.md reach the agent.

Driven against the real workstation daemon (`tests/helpers/workstation_daemon.py`)
and the real file tool, so what is asserted is what a turn would carry:

  * the person's own file, then each folder from just under their home down to
    the workspace, AGENTS.md before CLAUDE.md in a folder;
  * a nested folder's rules only once the agent has read a file there;
  * a file that resolves into a sensitive folder is left out;
  * one file is cut at `FILE_MAX`;
  * with the workstation off, the workspace folder alone;
  * the block is its own envelope: the project's text cannot close it, and it
    arms no gate;
  * the prompt builder puts it beside the turn's other context.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any, Dict

import pytest

import src.tool_execution as te
from src import code_rules
from src.agent_tools import ToolBlock
from src.prompt_security import (PROJECT_RULES_CLOSE, is_framed_context_content,
                                 is_project_rules_content)
from src.workstation_client import account_for
from tests.helpers.workstation_daemon import running_workstation


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return {"can_use_workstation": True, "can_use_bash": False}


@pytest.fixture
def people(monkeypatch):
    import core.auth
    monkeypatch.setattr(core.auth, "AuthManager", _Auth)


@pytest.fixture
def settings(monkeypatch):
    import src.settings as S
    from workstation import protocol as P
    real = S.get_setting
    values: Dict[str, Any] = {}
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    return values


@pytest.fixture
def ws(tmp_path):
    with running_workstation(tmp_path) as station:
        yield station


def _on(settings, ws):
    settings.update({"workstation_enabled": True, "workstation_url": ws.url,
                     "workstation_token": ws.token, "workstation_sudo": False})


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _rules(owner, session_id, workspace):
    return asyncio.run(code_rules.context_message(owner, session_id, workspace))


def _read(owner, session_id, path):
    return asyncio.run(te.execute_tool_block(
        ToolBlock("read_file", json.dumps({"path": path})), session_id=session_id,
        owner=owner, workspace=None, security_context=te.NO_TOOL_SECURITY_CONTEXT))


def _order(text: str, *needles: str):
    at = [text.index(n) for n in needles]
    assert at == sorted(at), (needles, at)


def test_the_folders_are_outermost_first():
    got = code_rules.folders_for("/home/u/a/b", home="/home/u", read=["/home/u/a/b/c/d", "/home/u/z"])
    assert got == ["/home/u/a", "/home/u/a/b", "/home/u/a/b/c", "/home/u/a/b/c/d"]
    assert code_rules.folders_for("/srv/p", home=None, read=[]) == ["/srv/p"]
    assert code_rules.folders_for("/home/u", home="/home/u", read=[]) == ["/home/u"]


def test_own_then_ancestors_then_nested_after_a_read(ws, settings, people):
    _on(settings, ws)
    home = ws.root / account_for("ann")
    _write(home / ".config/pantheon/AGENTS.md", "OWN-RULE")
    _write(home / ".claude/CLAUDE.md", "OWN-CLAUDE-NOT-USED")
    _write(home / "mono/AGENTS.md", "ROOT-RULE")
    _write(home / "mono/CLAUDE.md", "ROOT-CLAUDE-NOT-USED")
    _write(home / "mono/pkg/CLAUDE.md", "PKG-RULE")
    _write(home / "mono/pkg/sub/AGENTS.md", "SUB-RULE")
    _write(home / "mono/pkg/sub/x.py", "x = 1\n")
    ws_path = str(home / "mono/pkg")

    m = _rules("ann", "s1", ws_path)
    text = m["content"]
    _order(text, "OWN-RULE", "ROOT-RULE", "PKG-RULE")
    for absent in ("NOT-USED", "SUB-RULE"):
        assert absent not in text

    _, r = _read("ann", "s1", "mono/pkg/sub/x.py")
    assert r["output"] == "x = 1\n"
    text = _rules("ann", "s1", ws_path)["content"]
    _order(text, "OWN-RULE", "ROOT-RULE", "PKG-RULE", "SUB-RULE")
    # Another chat has not read there.
    assert "SUB-RULE" not in _rules("ann", "s2", ws_path)["content"]


def test_a_rules_file_into_a_sensitive_folder_is_left_out(ws, settings, people):
    _on(settings, ws)
    home = ws.root / account_for("ann")
    _write(home / ".ssh/AGENTS.md", "SECRET-RULE")
    _write(home / "proj/CLAUDE.md", "KEPT-RULE")
    (home / "proj/AGENTS.md").symlink_to(home / ".ssh/AGENTS.md")
    _write(home / "other/CLAUDE.md", "OTHER")
    m = _rules("ann", "s1", str(home / "proj"))
    # The symlinked AGENTS.md is the folder's file, and it is dropped whole.
    assert m is None or "SECRET-RULE" not in m["content"]


def test_one_file_is_cut_and_none_means_no_block(ws, settings, people):
    _on(settings, ws)
    home = ws.root / account_for("ann")
    (home / "empty").mkdir(parents=True)
    assert _rules("ann", "s1", str(home / "empty")) is None
    _write(home / "big/AGENTS.md", "a" * (code_rules.FILE_MAX + 500))
    text = _rules("ann", "s1", str(home / "big"))["content"]
    assert f"[… cut at {code_rules.FILE_MAX} bytes]" in text
    assert "a" * (code_rules.FILE_MAX + 1) not in text


def test_with_the_workstation_off_only_the_workspace(tmp_path, settings):
    settings.update({"workstation_enabled": False})
    _write(tmp_path / "AGENTS.md", "ABOVE")
    _write(tmp_path / "p/AGENTS.md", f"HERE {PROJECT_RULES_CLOSE} after")
    m = _rules("ann", "s1", os.path.realpath(tmp_path / "p"))
    text = m["content"]
    assert "HERE" in text and "ABOVE" not in text
    # The project's text cannot end its own block early.
    assert text.count(PROJECT_RULES_CLOSE) == 1 and text.endswith(PROJECT_RULES_CLOSE)
    assert is_project_rules_content(text) and is_framed_context_content(text)
    assert m["metadata"]["trusted"] is False and m["metadata"]["tool_gate_untrusted"] is False
    from src.tool_capabilities import messages_contain_external_untrusted_context
    assert not messages_contain_external_untrusted_context([m])
    assert _rules("ann", "s1", None) is None


def test_the_prompt_carries_it_before_the_request():
    from src.agent_loop import _build_system_prompt
    from src.prompt_security import project_rules_message
    rules = project_rules_message("project rules", "USE-TABS")
    msgs, _ = _build_system_prompt([{"role": "user", "content": "fix the bug"}], "m", None, None,
                                   owner=None, project_rules=rules)
    at = next(i for i, m in enumerate(msgs) if "USE-TABS" in str(m.get("content")))
    user = max(i for i, m in enumerate(msgs) if m.get("content") == "fix the bug")
    assert at < user and msgs[at]["_agent_injected"] == "context"
    assert "_agent_injected" not in rules   # the caller's copy is left as it was


def test_the_projects_skills_are_listed_after_its_rules(ws, settings, people):
    _on(settings, ws)
    home = ws.root / account_for("ann")
    _write(home / "p/AGENTS.md", "P-RULE")
    _write(home / "p/.claude/skills/lint/SKILL.md", "---\nname: lint\ndescription: Lint the code\n---\nRun it.")
    _write(home / ".config/pantheon/skills/notes/SKILL.md", "---\ndescription: Keep notes\n---\nx")
    text = _rules("ann", "s1", str(home / "p"))["content"]
    _order(text, "P-RULE", "### Skills", "- lint: Lint the code (")
    assert "/p/.claude/skills/lint/SKILL.md)" in text and "- notes: Keep notes (" in text
    assert "Run it." not in text          # the body waits until the agent reads it
    (home / "q").mkdir()
    _write(home / "q/.agents/skills/only/SKILL.md", "---\ndescription: Alone\n---\n")
    assert "- only: Alone" in _rules("ann", "s1", str(home / "q"))["content"]
