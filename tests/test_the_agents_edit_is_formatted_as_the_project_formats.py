# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2324` (`code-ide` P5) — the agent's edit, run through the project's formatter.

The real file tools against the real workstation daemon, with stand-in
formatters on the PATH (each marks the file it was run on), so what is pinned
is when a formatter runs, not how well it formats:

  * with the formatter's config in the project (in the file's folder or one
    above it, up to the workspace) the written file is formatted, and the
    result says so;
  * with no config, or outside the workspace, or with no workspace, or with
    the formatter not installed, the file is left exactly as written;
  * a formatter that fails leaves the file as written and the result says why;
  * `apply_patch` and `edit_file` are formatted as `write_file` is;
  * the checkpoint after the call holds the formatted file.
"""
from __future__ import annotations

import asyncio
import json
import os
import stat
from pathlib import Path
from typing import Any, Dict

import pytest

import src.tool_execution as te
from src.agent_tools import ToolBlock
from src.workstation_client import account_for
from tests.helpers.workstation_daemon import running_workstation


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return {"can_use_workstation": True, "can_use_bash": False}


def _tool(folder: Path, name: str, body: str) -> None:
    p = folder / name
    p.write_text("#!/bin/sh\n" + body)
    p.chmod(p.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)


@pytest.fixture
def station(tmp_path, monkeypatch):
    import core.auth
    import src.settings as S
    from workstation import protocol as P
    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    bin_dir = tmp_path / "fake-bin"
    bin_dir.mkdir()
    # Each stand-in appends a line naming itself, the way a test can see it ran.
    _tool(bin_dir, "ruff", 'for a; do f=$a; done\nprintf "# ruff\\n" >> "$f"\n')
    _tool(bin_dir, "gofmt", 'for a; do f=$a; done\necho "gofmt: syntax error at 3:1" >&2\nexit 2\n')
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        home = ws.root / account_for("ann")
        (home / "proj").mkdir(parents=True)
        yield home


def _call(tool, content, *, workspace):
    return asyncio.run(te.execute_tool_block(
        ToolBlock(tool, json.dumps(content) if not isinstance(content, str) else content),
        session_id="s1", owner="ann", workspace=workspace,
        security_context=te.NO_TOOL_SECURITY_CONTEXT))


def test_with_the_projects_config_the_file_is_formatted(station):
    home = station
    (home / "proj/ruff.toml").write_text("line-length = 100\n")
    ws = str(home / "proj")
    _, r = _call("write_file", {"path": "pkg/a.py", "content": "x=1\n"}, workspace=ws)
    assert (home / "proj/pkg/a.py").read_text() == "x=1\n# ruff\n"
    assert "Formatted as the project formats it" in r["note"] and "a.py (ruff)" in r["note"]

    _, r = _call("edit_file", {"path": "pkg/a.py", "old_string": "x=1", "new_string": "x=2"}, workspace=ws)
    assert (home / "proj/pkg/a.py").read_text() == "x=2\n# ruff\n# ruff\n"

    _, r = _call("apply_patch", "*** Begin Patch\n*** Add File: b.py\n+y = 1\n*** End Patch", workspace=ws)
    assert (home / "proj/b.py").read_text() == "y = 1\n# ruff\n"


def test_a_pyproject_section_counts_and_a_bare_pyproject_does_not(station):
    home = station
    ws = str(home / "proj")
    (home / "proj/pyproject.toml").write_text("[project]\nname = 'x'\n")
    _call("write_file", {"path": "a.py", "content": "a\n"}, workspace=ws)
    assert (home / "proj/a.py").read_text() == "a\n"
    (home / "proj/pyproject.toml").write_text("[project]\nname = 'x'\n\n[tool.ruff]\nline-length = 90\n")
    _call("write_file", {"path": "a.py", "content": "a\n"}, workspace=ws)
    assert (home / "proj/a.py").read_text() == "a\n# ruff\n"


def test_no_config_no_workspace_or_outside_it_is_left_as_written(station):
    home = station
    ws = str(home / "proj")
    _, r = _call("write_file", {"path": "a.py", "content": "x=1\n"}, workspace=ws)
    assert (home / "proj/a.py").read_text() == "x=1\n" and "Formatted" not in str(r.get("note"))
    # A config above the workspace is not the project's.
    (home / "ruff.toml").write_text("")
    _call("write_file", {"path": "a.py", "content": "x=1\n"}, workspace=ws)
    assert (home / "proj/a.py").read_text() == "x=1\n"
    (home / "proj/ruff.toml").write_text("")
    _call("write_file", {"path": str(home / "elsewhere.py"), "content": "x=1\n"}, workspace=ws)
    assert (home / "elsewhere.py").read_text() == "x=1\n"
    _call("write_file", {"path": "proj/c.py", "content": "x=1\n"}, workspace=None)
    assert (home / "proj/c.py").read_text() == "x=1\n"
    # Installed nowhere: terraform, with its lock file.
    (home / "proj/.terraform.lock.hcl").write_text("")
    _, r = _call("write_file", {"path": "m.tf", "content": "a=1\n"}, workspace=ws)
    assert (home / "proj/m.tf").read_text() == "a=1\n" and "terraform" not in str(r.get("note"))


def test_a_failing_formatter_leaves_the_file_and_says_why(station):
    home = station
    ws = str(home / "proj")
    (home / "proj/go.mod").write_text("module x\n")
    _, r = _call("write_file", {"path": "m.go", "content": "package main\n"}, workspace=ws)
    assert (home / "proj/m.go").read_text() == "package main\n"
    assert "gofmt could not format" in r["note"] and "syntax error at 3:1" in r["note"]


def test_the_checkpoint_after_holds_the_formatted_file(station):
    from src import code_checkpoints as C
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    home = station
    ws = str(home / "proj")
    (home / "proj/ruff.toml").write_text("")
    _call("write_file", {"path": "a.py", "content": "x=1\n"}, workspace=ws)
    client, account = workstation_for("ann")

    async def diff():
        h = await _home_path(client, account)
        listed = await C.list_checkpoints(client, account, h, ws)
        return await C.diff(client, account, h, ws, listed[-1]["id"], listed[0]["id"])
    got = asyncio.run(diff())
    assert [f["after"] for f in got["files"]] == ["x=1\n# ruff\n"]
