# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2470`. A shell or script the agent ran on this machine got every secret the server had.

`_direct_fallback` built the agent's host environment as `{**os.environ, ...}`,
a background job got `{**os.environ, $PANTHEON_PROJECTS}`, and `bash` or
`python` called with no environment inherited the server's own. One `env`
printed the admin password, the OAuth client secrets, the provider keys and
the GitHub and workstation tokens, which a Docker install passes as variables.

Now every one of them gets `src.agent_env.agent_subprocess_env`: what a shell
needs to run, nothing whose name reads like a credential, and a proxy only
when its address holds no user name or password. Odysseus closed the same gap
in `2a3d0c67`; the allowlist here is Pantheon's own, with the Windows names Git
Bash needs and the certificate and proxy names an operator's network needs.
"""
import asyncio
import os
import sys

import pytest

from src.agent_env import agent_subprocess_env

SECRETS = {
    "PANTHEON_ADMIN_PASSWORD": "hunter2",
    "OPENAI_API_KEY": "sk-test",
    "GOOGLE_OAUTH_CLIENT_SECRET": "g-secret",
    "PANTHEON_GITHUB_TOKEN": "ghp_test",
    "DATABASE_URL": "postgresql://u:p@db/pantheon",
    "PATH_TOKEN": "named-like-a-path",
}


def test_only_what_a_shell_needs_is_passed():
    env = agent_subprocess_env(source={"PATH": "/usr/bin", "LANG": "C.UTF-8",
                                       "TZ": "UTC", **SECRETS,
                                       "SOME_APP_SETTING": "x"})
    assert env == {"PATH": "/usr/bin", "LANG": "C.UTF-8", "TZ": "UTC"}


def test_a_name_on_the_list_that_reads_like_a_credential_is_not_passed():
    # Windows keeps names in upper case and compares them without case.
    env = agent_subprocess_env(source={"Path": "C:\\Windows", "SystemRoot": "C:\\Windows",
                                       "PROGRAMFILES": "C:\\Program Files"})
    assert env == {"Path": "C:\\Windows", "SystemRoot": "C:\\Windows",
                   "PROGRAMFILES": "C:\\Program Files"}


@pytest.mark.parametrize("value, passed", [
    ("http://proxy.lan:3128", True),
    ("proxy.lan:3128", True),
    ("http://user:pass@proxy.lan:3128", False),
    ("http://token@proxy.lan:3128", False),
    ("http://proxy.lan:3128,http://u:p@other:1", False),
])
def test_a_proxy_is_passed_only_without_credentials(value, passed):
    env = agent_subprocess_env(source={"HTTPS_PROXY": value, "no_proxy": "localhost"})
    assert ("HTTPS_PROXY" in env) is passed
    assert env["no_proxy"] == "localhost"


def test_what_the_caller_adds_is_kept():
    env = agent_subprocess_env({"PANTHEON_PROJECTS": "/projects/me", "HOME": "/w"},
                               source={"PATH": "/bin", **SECRETS})
    assert env == {"PATH": "/bin", "PANTHEON_PROJECTS": "/projects/me", "HOME": "/w"}


@pytest.fixture
def server_secrets(monkeypatch):
    for name, value in SECRETS.items():
        monkeypatch.setenv(name, value)
    return SECRETS


def test_python_with_no_environment_given_cannot_print_a_secret(server_secrets, tmp_path,
                                                                 monkeypatch):
    from src.agent_tools import subprocess_tools
    monkeypatch.setattr("src.tool_execution.agent_cwd", lambda: str(tmp_path))
    result = asyncio.run(subprocess_tools.PythonTool().execute(
        "import os; print(sorted(os.environ))", {"session_id": None}))
    assert result["exit_code"] == 0, result
    out = str(result)
    for name in server_secrets:
        assert name not in out


@pytest.mark.skipif(sys.platform == "win32", reason="bash env listing")
def test_the_host_fallback_shell_cannot_print_a_secret(server_secrets, tmp_path, monkeypatch):
    from src import tool_execution
    seen = {}

    async def handler(content, ctx):
        seen.update(ctx["subproc_env"])
        return {"output": "", "exit_code": 0}

    monkeypatch.setattr(tool_execution, "agent_cwd", lambda: str(tmp_path))
    monkeypatch.setattr(tool_execution, "_AGENT_WORKDIR", str(tmp_path), raising=False)
    from src.agent_tools import TOOL_HANDLERS
    monkeypatch.setitem(TOOL_HANDLERS, "bash", handler)
    asyncio.run(tool_execution._direct_fallback("bash", "env", owner=None))
    assert seen, "the fallback never reached the bash tool"
    for name in server_secrets:
        assert name not in seen
    assert seen.get("PATH") == os.environ.get("PATH")


@pytest.mark.skipif(sys.platform == "win32", reason="bash env listing")
def test_a_command_run_beside_git_cannot_print_a_secret(server_secrets, tmp_path, monkeypatch):
    """`git` and `shell_with_login` run through one place (`git_tools._Place`);
    on this machine it starts them as every other agent command is started, and
    git still finds the person's settings and keys."""
    from src.agent_tools import git_tools
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("SSH_AUTH_SOCK", "/run/agent.sock")
    place = git_tools._Place(None, None)
    assert not place.in_workstation
    ran = asyncio.run(place.run("env", cwd=str(tmp_path), env={"LOGIN_USER": "rowan"}, timeout=20))
    assert ran["exit_code"] == 0, ran
    for name, value in server_secrets.items():
        assert name not in ran["stdout"] and value not in ran["stdout"]
    for line in (f"HOME={tmp_path}", "SSH_AUTH_SOCK=/run/agent.sock", "LOGIN_USER=rowan"):
        assert line in ran["stdout"].splitlines()


@pytest.mark.skipif(sys.platform == "win32", reason="bash env listing")
def test_git_has_what_it_needs_and_only_its_own_way_out_has_the_proxys_password(
        server_secrets, tmp_path, monkeypatch):
    """The name a commit is signed off with, and the folder of the keys it is
    signed with, are no secrets. A proxy that asks for a password is given it by
    Pantheon's own fetch, pull, push and clone, and by nothing a model wrote."""
    from src.agent_tools import git_tools
    own = {"GIT_AUTHOR_NAME": "Op", "GIT_AUTHOR_EMAIL": "op@example.com", "GIT_AUTHOR_DATE": "2026-01-01",
           "GIT_COMMITTER_NAME": "Op", "GNUPGHOME": "/keys"}
    proxy = "http://rowan:open@proxy.lan:3128"
    for name, value in {**own, "https_proxy": proxy, "GIT_AUTH_TOKEN": "t0k"}.items():
        monkeypatch.setenv(name, value)
    place = git_tools._Place(None, None)

    def lines(**how):
        return asyncio.run(place.run("env", cwd=str(tmp_path), env={}, timeout=20, **how))["stdout"].splitlines()
    for got in (lines(), lines(reaches=True)):
        assert {f"{name}={value}" for name, value in own.items()} <= set(got)
        assert not any("t0k" in line or "hunter2" in line for line in got)
    assert not any("proxy.lan" in line for line in lines())
    assert f"https_proxy={proxy}" in lines(reaches=True)


def test_only_a_git_command_that_reaches_a_remote_is_given_the_proxy(tmp_path, monkeypatch):
    from src.agent_tools import git_tools
    seen = {}

    async def run(self, command, cwd, env, timeout, stdin=None, *, reaches=False):
        seen[command.rsplit("submodule.recurse=false", 1)[1].split()[-1]] = reaches
        return {"stdout": "https://example.com/a.git", "stderr": "", "exit_code": 0, "timed_out": False}
    monkeypatch.setattr(git_tools._Place, "run", run)
    monkeypatch.setattr("src.git_accounts.identity", lambda db, owner: None)
    monkeypatch.setattr("src.git_accounts.credential_for", lambda db, owner, host: ("u", "t"))
    for action in ("status", "push"):
        asyncio.run(git_tools.run_git({"action": action, "repo": str(tmp_path)}, owner=None))
    assert seen == {"--branch)": False, "origin)": False, "HEAD)": True}
