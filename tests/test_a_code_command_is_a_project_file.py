# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2324` (`code-ide` P5) — the Code chat's slash commands.

The real routes through `TestClient`, against a real workstation daemon, and
the chat model's parser under node. Pinned:

  * a project's command files are its commands, OpenCode's and Claude Code's
    folders too, a sub-folder making `folder:name`; the project's beats the
    person's own, and a project file replaces Pantheon's `/init`;
  * `$ARGUMENTS`, `$1`, `$2` substitute, and `` !`cmd` `` runs in the project
    folder with the arguments quoted, so what was typed is never more shell;
  * a skill folder is a command that points the agent at its SKILL.md;
  * an MCP server's prompts are commands for a person who may use MCP, and
    for nobody else;
  * a command's agent and model come back with its message;
  * `/undo`, `/redo`, `/btw` are never files, and one person's commands are
    not another's.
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


def _list(code, who, project):
    r = code.client.get("/api/code/commands", params={"project": project}, headers={"x-test-user": who})
    assert r.status_code == 200, r.text
    return {c["name"]: c for c in r.json()["commands"]}


def _expand(code, who, project, name, arguments=""):
    return code.client.post("/api/code/commands/expand", headers={"x-test-user": who},
                            json={"project": project, "name": name, "arguments": arguments})


@pytest.fixture
def project(code):
    home = _home("ann")
    root = f"{home}/projects/demo"
    _files("ann", root, {
        "README.md": "demo\n",
        ".pantheon/commands/fix.md": "---\ndescription: Fix an issue\nagent: reviewer\n"
                                     "model: anthropic/claude-x\nargument-hint: <issue> <area>\n---\n"
                                     "Fix issue $1 in $2. Whole ask: $ARGUMENTS",
        ".claude/commands/fix.md": "CLAUDE FIX, NOT USED",
        ".claude/commands/git/commit.md": "Commit with message: $ARGUMENTS",
        ".opencode/commands/where.md": "Branch: !`git branch --show-current 2>/dev/null || echo none`\n"
                                       "Here: !`pwd`\nEcho: !`printf '%s|' $1 $2`",
        ".opencode/commands/undo.md": "never a command",
        ".claude/commands/init.md": "PROJECT INIT $ARGUMENTS",
        ".agents/skills/deploy/SKILL.md": "---\nname: deploy\ndescription: Ship to staging\n---\nSteps.",
        ".claude/commands/plain.md": "# Tidy up\nTidy the imports.",
    })
    _files("ann", home, {
        ".config/pantheon/commands/mine.md": "Mine: $ARGUMENTS",
        ".claude/commands/fix.md": "USER FIX, NOT USED",
    })
    return root


def test_the_commands_come_from_the_project_and_the_persons_own(code, project):
    got = _list(code, "ann", project)
    assert got["fix"]["source"] == "project" and got["fix"]["description"] == "Fix an issue"
    assert got["fix"]["path"].endswith("/.pantheon/commands/fix.md")
    assert got["git:commit"]["source"] == "project"
    assert got["mine"]["source"] == "user"
    assert got["init"]["source"] == "project"          # replaces Pantheon's own
    assert got["review"]["source"] == "builtin"
    assert got["deploy"]["source"] == "skill" and got["deploy"]["description"] == "Ship to staging"
    assert got["plain"]["description"] == "Tidy up"
    for reserved in ("undo", "redo", "btw"):
        assert reserved not in got
    assert all("body" not in c for c in got.values())


def test_arguments_substitute_and_the_agent_and_model_come_back(code, project):
    r = _expand(code, "ann", project, "fix", '42 "the parser"')
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["text"] == 'Fix issue 42 in the parser. Whole ask: 42 "the parser"'
    assert (got["agent"], got["model"], got["source"]) == ("reviewer", "anthropic/claude-x", "project")
    # A file with no placeholder gets what was typed after it.
    assert _expand(code, "ann", project, "plain", "only src/").json()["text"] == \
        "# Tidy up\nTidy the imports.\n\nonly src/"
    assert _expand(code, "ann", project, "init", "stress tests").json()["text"] == "PROJECT INIT stress tests"


def test_a_shell_line_runs_in_the_project_with_the_arguments_quoted(code, project):
    got = _expand(code, "ann", project, "where", "'a b' ';touch PWNED'").json()["text"]
    assert f"Here: {project}" in got
    assert "Branch: none" in got
    assert "Echo: a b|;touch PWNED|" in got
    from src.workstation_access import workstation_for
    client, account = workstation_for("ann", auth_manager=_Auth())
    listing = asyncio.run(client.list(account, project))
    assert "PWNED" not in {e.get("name") or str(e.get("path", "")).rsplit("/", 1)[-1]
                           for e in listing.get("entries") or ()}


def test_a_skill_command_points_at_its_file(code, project):
    got = _expand(code, "ann", project, "deploy", "the api").json()["text"]
    assert got.startswith("Use the skill “deploy”: read ") and "/.agents/skills/deploy/SKILL.md" in got
    assert got.endswith("the api")


def test_an_unknown_command_and_another_persons(code, project):
    r = _expand(code, "ann", project, "nope")
    assert r.status_code == 404 and "/nope" in r.json()["detail"]
    assert _expand(code, "ann", project, "bad name").status_code == 400
    # cal cannot name ann's project at all.
    r = code.client.get("/api/code/commands", params={"project": project}, headers={"x-test-user": "cal"})
    assert r.status_code in (403, 404)


class _Prompt:
    def __init__(self, name, description, args):
        self.name, self.description = name, description
        self.arguments = [type("A", (), {"name": a})() for a in args]


class _Session:
    async def list_prompts(self):
        return type("R", (), {"prompts": [_Prompt("summarize", "Summarize a ticket", ["ticket", "tone"])]})()

    async def get_prompt(self, name, arguments):
        text = f"{name}: ticket={arguments.get('ticket')} tone={arguments.get('tone')}"
        content = type("C", (), {"text": text})()
        return type("G", (), {"messages": [type("M", (), {"content": content})()]})()


class _Mgr:
    _sessions = {"srv1": _Session()}
    _connections = {"srv1": {"name": "Tickets Hub"}}


def test_mcp_prompts_are_commands_for_a_person_who_may_use_mcp(code, project, monkeypatch):
    import src.code_commands as K
    import src.tool_utils as TU
    monkeypatch.setattr(TU, "get_mcp_manager", lambda: _Mgr())
    K._mcp_cache.clear()
    monkeypatch.setattr(K, "_mcp_allowed", lambda owner: False)
    assert "mcp:Tickets-Hub:summarize" not in _list(code, "ann", project)
    monkeypatch.setattr(K, "_mcp_allowed", lambda owner: True)
    got = _list(code, "ann", project)["mcp:Tickets-Hub:summarize"]
    assert got["source"] == "mcp" and got["argument_hint"] == "<ticket> <tone>"
    r = _expand(code, "ann", project, "mcp:Tickets-Hub:summarize", "T-9 very calm")
    assert r.json()["text"] == "summarize: ticket=T-9 tone=very calm"


def test_substitute_by_itself():
    from src.code_commands import substitute
    assert substitute("a $1 b $2 c $3", "x y") == "a x b y c "
    assert substitute(r"keep \$1 and $10", " ".join(str(i) for i in range(1, 11))) == r"keep \$1 and 10"
    assert substitute("run $ARGUMENTS", "a 'b c'", quote=True) == "run a 'b c'"


_NODE = r"""
import M from './codeChatModel.js';
const out = {
  cmd: M.intentOf('/fix 42 the parser'),
  ns: M.intentOf('/git:commit wip'),
  lit: M.intentOf('//etc/hosts is odd'),
  path: M.intentOf('/usr/bin/env is missing'),
  undo: M.intentOf('/undo'),
  at0: M.commandAt('/fi', 3),
  at1: M.commandAt('/fix 4', 6),
  at2: M.commandAt('hello /x', 8),
  pick: M.commandsFor([{name:'review',description:'x'},{name:'fix',description:'y'},{name:'prefix',description:'z'},{name:'other',description:'fix it'}], 'fix').map((c) => c.name),
  model: (M.modelFor([{model:'claude-x'},{model:'qwen'}], 'anthropic/claude-x') || {}).model,
  none: M.modelFor([{model:'qwen'}], 'gpt-9'),
};
console.log(JSON.stringify(out));
"""


def test_the_chat_reads_a_command(tmp_path):
    if not shutil.which("node"):
        pytest.skip("node is not installed")
    shutil.copy(ROOT / "static/js/codeChatModel.js", tmp_path / "codeChatModel.js")
    (tmp_path / "run.mjs").write_text(_NODE)
    got = json.loads(subprocess.run(["node", str(tmp_path / "run.mjs")], capture_output=True,
                                    text=True, check=True).stdout)
    assert got["cmd"] == {"kind": "command", "name": "fix", "args": "42 the parser", "text": "/fix 42 the parser"}
    assert got["ns"]["name"] == "git:commit"
    assert got["lit"] == {"kind": "message", "text": "/etc/hosts is odd"}
    assert got["path"]["kind"] == "message"
    assert got["undo"] == {"kind": "undo"}
    assert got["at0"] == {"query": "fi", "to": 3} and got["at1"] is None and got["at2"] is None
    assert got["pick"] == ["fix", "prefix", "other"]
    assert got["model"] == "claude-x" and got["none"] is None
