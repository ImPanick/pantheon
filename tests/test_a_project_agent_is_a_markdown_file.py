# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2324` (`code-ide` P5) — a project's own agents, from Markdown
(`src/code_agents.py`).

The real route and the real folder scan against a real workstation daemon,
the turn's policy as the chat builds it, and the picker's options under
node. Pinned:

  * OpenCode's and Claude Code's agent folders are read, the project's
    beating the person's own, a disabled file and a file with no prompt left
    out, a sub-folder making `folder:name`;
  * OpenCode's `tools` map and `permission: deny` take tools away; Claude
    Code's `tools` list is the whole kit; a name Pantheon has no tool for
    gives nothing;
  * summoned, a project agent only narrows: its kit and denials cut the
    turn's tools, and the turn's own approvals (the effects that ask and that
    are never allowed) stay exactly as they were — a file anyone committed
    cannot loosen a gate;
  * its prompt goes in as project rules, never as the person's own context;
  * a command's `agent:` names the project's agent first;
  * another person cannot list ann's project's agents.
"""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

ROOT = Path(__file__).resolve().parents[1]

_USERS = {
    "ann": {"admin": False, "privs": {"can_use_workstation": True}},
    "cal": {"admin": False, "privs": {"can_use_workstation": True}},
}


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return bool(_USERS.get(username, {}).get("admin"))

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}).get("privs", {}))


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import routes.code_routes as code_routes
    import src.settings as S
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        yield type("Code", (), {"client": TestClient(app), "ws": ws})
    code_routes._vetted.clear()


def _home(who: str) -> str:
    from src.agent_tools.workstation_tools import _home_path
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        await client.ensure(account)
        return await _home_path(client, account)
    return asyncio.run(go())


def _files(who: str, base: str, files: Dict[str, str]) -> None:
    from src.workstation_access import workstation_for
    client, account = workstation_for(who, auth_manager=_Auth())

    async def go():
        for rel, text in files.items():
            await client.write(account, f"{base}/{rel}", text.encode(), make_dirs=True)
    asyncio.run(go())


REVIEWER = """---
description: Reviews code for quality and security
mode: subagent
model: anthropic/claude-x
tools:
  write: false
  edit: false
permission:
  bash:
    "git *": allow
    "*": deny
  webfetch: ask
---
You review. You never change a file.
"""

TESTER = """---
name: test-runner
description: |
  Runs the tests.
  Says which failed: and why
tools: Read, Grep, Bash, mcp__tickets__open
---
Run the tests and report.
"""


@pytest.fixture
def project(code):
    home = _home("ann")
    root = f"{home}/projects/demo"
    _files("ann", root, {
        "README.md": "demo\n",
        ".opencode/agent/reviewer.md": REVIEWER,
        ".claude/agents/tester.md": TESTER,
        ".claude/agents/reviewer.md": "---\ndescription: SHADOWED\n---\nNot used.",
        ".pantheon/agents/team/docs.md": "---\ndescription: Writes docs\n---\nWrite docs.",
        ".pantheon/agents/off.md": "---\ndisable: true\n---\nNever listed.",
        ".pantheon/agents/empty.md": "---\ndescription: nothing\n---\n",
        ".pantheon/commands/check.md": "---\nagent: reviewer\n---\nCheck $ARGUMENTS",
        ".pantheon/commands/hall.md": "---\nagent: librarian\n---\nFind $ARGUMENTS",
    })
    _files("ann", home, {
        ".config/opencode/agent/mine.md": "---\ndescription: Mine\nmode: primary\n---\nMy own agent.",
        ".claude/agents/reviewer.md": "---\ndescription: USER SHADOWED\n---\nNot used.",
    })
    return root


def _agents(code, who, project):
    return code.client.get("/api/code/agents", params={"project": project}, headers={"x-test-user": who})


def test_the_agents_come_from_both_tools_folders_the_project_first(code, project):
    r = _agents(code, "ann", project)
    assert r.status_code == 200, r.text
    got = {a["name"]: a for a in r.json()["agents"]}
    assert set(got) == {"reviewer", "test-runner", "team:docs", "mine"}
    assert got["reviewer"]["description"] == "Reviews code for quality and security"
    assert got["reviewer"]["path"].endswith("/.opencode/agent/reviewer.md")
    assert (got["reviewer"]["mode"], got["reviewer"]["model"]) == ("subagent", "anthropic/claude-x")
    assert got["reviewer"]["id"] == "project:reviewer"
    assert got["mine"]["source"] == "user" and got["mine"]["mode"] == "primary"
    assert got["test-runner"]["description"] == "Runs the tests. Says which failed: and why"
    assert "prompt" not in got["reviewer"]


def test_tools_maps_lists_and_permissions(code, project):
    got = {a["name"]: a for a in _agents(code, "ann", project).json()["agents"]}
    # OpenCode: everything but what is switched off or denied.
    assert got["reviewer"]["tools"] is None
    assert set(got["reviewer"]["denied"]) == {"write_file", "edit_file", "apply_patch", "bash"}
    # `webfetch: ask` loosens and tightens nothing: the card asks as it always does.
    assert "web_fetch" not in got["reviewer"]["denied"]
    # Claude Code: the list is the kit; a tool Pantheon does not have is not added.
    assert got["test-runner"]["tools"] == ["bash", "grep", "read_file"]
    assert got["team:docs"]["tools"] is None and got["team:docs"]["denied"] == []


def test_another_person_cannot_list_them(code, project):
    assert _agents(code, "cal", project).status_code in (403, 404)


def _base_policy():
    from dataclasses import replace
    from src.tool_policy import ToolPolicy
    return replace(ToolPolicy(), disabled_tools=frozenset({"python"}),
                   ask_effects=frozenset({"writes_outside"}), never_effects=frozenset({"pays"}))


def test_summoned_it_narrows_and_keeps_the_turns_gates(code, project):
    from src import code_agents as A
    from src.prompt_security import PROJECT_RULES_OPEN

    rev = asyncio.run(A.summon("ann", project, "project:reviewer", mode="agent"))
    base = _base_policy()
    p = rev.policy(base)
    assert p.allowed_tools is None                       # a map takes away, it does not list
    assert {"python", "write_file", "edit_file", "apply_patch", "bash"} <= set(p.disabled_tools)
    assert p.ask_effects == base.ask_effects and p.never_effects == base.never_effects
    assert "reviewer" in p.reasons["bash"]
    assert rev.tools == [] and rev.keeps_skills
    # The prompt is project rules, never the person's own context.
    (msg,) = rev.messages
    assert PROJECT_RULES_OPEN in msg["content"] and "You review. You never change a file." in msg["content"]
    assert msg.get("trusted") is not True

    tester = asyncio.run(A.summon("ann", project, "test-runner", mode="agent"))
    p2 = tester.policy(base)
    assert p2.allowed_tools == frozenset({"read_file", "grep", "bash"})
    assert p2.allowed_owner == "this agent's"
    assert p2.ask_effects == base.ask_effects and p2.never_effects == base.never_effects
    # A turn already narrower stays narrower.
    from dataclasses import replace
    p3 = tester.policy(replace(base, allowed_tools=frozenset({"read_file", "ls"})))
    assert p3.allowed_tools == frozenset({"read_file"})


def test_summon_refuses_in_a_sentence(code, project):
    from src import code_agents as A
    from src.agents.summon import SummonRefused

    for args, kwargs in (((project, "project:nope"), {"mode": "agent"}),
                         ((None, "project:reviewer"), {"mode": "agent"}),
                         ((project, "project:reviewer"), {"mode": "chat"})):
        with pytest.raises(SummonRefused) as e:
            asyncio.run(A.summon("ann", *args, **kwargs))
        assert e.value.sentence.endswith(".")
    # cal's workstation has no such project: nothing of ann's is read.
    with pytest.raises(SummonRefused):
        asyncio.run(A.summon("cal", project, "project:reviewer", mode="agent"))


def test_a_commands_agent_names_the_projects_first(code, project):
    def expand(name):
        r = code.client.post("/api/code/commands/expand", headers={"x-test-user": "ann"},
                             json={"project": project, "name": name, "arguments": "x"})
        assert r.status_code == 200, r.text
        return r.json()["agent"]
    assert expand("check") == "project:reviewer"
    assert expand("hall") == "librarian"


def test_the_frontmatter_reader_by_itself():
    from src.code_agents import agent_from, frontmatter
    fields, body = frontmatter("---\na: 1\nb:\n  - x\n  - y\nc: {d: false, e: true}\nyes: no\n---\nBody")
    assert fields == {"a": 1, "b": ["x", "y"], "c": {"d": False, "e": True}, "yes": False} and body == "Body"
    assert frontmatter("no header") == ({}, "no header")
    assert agent_from("x.txt", "hi", source="project", path="p") is None
    assert agent_from("bad name.md", "hi", source="project", path="p") is None
    a = agent_from("w.md", "---\ntools:\n  \"*\": false\n  read: true\n---\nGo", source="project", path="p")
    assert "bash" in a.denied and "read_file" in a.denied   # `*: false` is every tool, as OpenCode reads it


SCRIPT = r"""
import * as M from './codeChatModel.js';
console.log(JSON.stringify(M.agentOptions([
  { id: 'project:reviewer', name: 'reviewer', description: 'Reviews', mode: 'subagent', source: 'project', tools: null, denied: ['bash'], model: 'x/y' },
  { id: 'project:mine', name: 'mine', description: '', mode: 'primary', source: 'user', tools: ['read_file'], denied: [] },
  { name: 'no id' },
])));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_pickers_options(tmp_path):
    shutil.copy(ROOT / "static" / "js" / "codeChatModel.js", tmp_path / "codeChatModel.js")
    (tmp_path / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.strip().splitlines()[-1])
    assert [o["value"] for o in got] == ["", "project:reviewer", "project:mine"]
    assert got[1]["label"] == "reviewer (subagent)" and got[2]["label"] == "mine"
    assert "not bash" in got[1]["title"] and "Model: x/y" in got[1]["title"]
    assert "yours" in got[2]["title"] and "only read_file" in got[2]["title"]
