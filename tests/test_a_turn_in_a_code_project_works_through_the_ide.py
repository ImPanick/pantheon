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


# The owner, the same night: "Also need to ensure it uses git when available
# and when directed. Writing PR's doing merge requests on behalf of the user".

def test_a_turn_in_a_project_has_git_and_is_told_when_to_use_it(loop, tmp_path):
    import src.agent_loop as al
    al_, offered = loop
    assert "git" in _offered(al_, offered, tmp_path)
    rules = al._workspace_coding_rules("/proj")
    assert "- When the folder is a git repository, use `git`" in rules
    assert "use `git`" not in al.prune_rules_to_available_tools(rules, {"read_file"})


def test_a_goal_lead_commits_on_its_own_and_asks_before_it_reaches_out():
    from src.apollo import goal_lead as G
    import json
    from src.tool_capabilities import call_destroys, capabilities_for_action
    kit = G._kit(None)
    assert "git" in kit and "computer" in kit
    table = G._effects(kit)
    assert table["write_workspace"] == "allow" and table["external_side_effect"] == "ask"

    def effects(action):
        return {e.value for e in capabilities_for_action("git", json.dumps({"action": action})).effects}
    assert "external_side_effect" not in effects("commit")
    assert effects("pull_request") == effects("push")
    assert "destructive" not in effects("pull_request")
    assert call_destroys("git", json.dumps({"action": "pull_request", "title": "x"})) is None


def test_pull_request_arguments_are_checked():
    from src.agent_tools import git_tools as T
    args, problem = T.parse_args({"action": "pr", "title": "Fix the footer", "base": "dev"})
    assert problem is None and args["action"] == "pull_request" and args["remote"] == "origin"
    assert T.describe(args) == "open pull request “Fix the footer” into dev"
    assert T.parse_args({"action": "merge_request"})[1].startswith("A pull request needs a title")
    assert "branch name" in T.parse_args({"action": "pull_request", "title": "x", "base": "-x"})[1]


def test_the_forge_is_read_from_the_remote():
    from src.agent_tools.git_tools import forge_of, host_of
    for url, want in (("https://github.com/ImPanick/pantheon.git", ("github", "ImPanick/pantheon")),
                      ("git@github.com:ImPanick/pantheon.git", ("github", "ImPanick/pantheon")),
                      ("https://gitlab.com/group/sub/app", ("gitlab", "group/sub/app")),
                      ("https://code.example.org/a/b.git", None)):
        assert forge_of(url, host_of(url)) == want


class _Place:
    def __init__(self, branch="feature/footer", default="origin/dev"):
        self.out = {"HEAD": branch, "refs/remotes/origin/HEAD": default}

    async def run(self, command, cwd, env, timeout):
        ref = command.split()[-1].rstrip(")").strip("'")
        return {"exit_code": 0, "stdout": self.out[ref] + "\n"}


class _Response:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return self._body


def _open(monkeypatch, url, response, **args):
    from src import paced_http
    from src.agent_tools import git_tools as T
    sent = {}

    async def post(u, **kw):
        sent.update(url=u, **kw)
        return response
    monkeypatch.setattr(paced_http, "post", post)
    parsed, _ = T.parse_args({"action": "pull_request", "title": "Fix the footer", "body": "Why.", **args})
    got = asyncio.run(T._open_pull_request(parsed, _Place(), "/proj", url, T.host_of(url), "tok-123"))
    return got, sent


def test_a_pull_request_opens_on_github_as_the_person(monkeypatch):
    got, sent = _open(monkeypatch, "git@github.com:ImPanick/pantheon.git",
                      _Response(201, {"number": 7, "html_url": "https://github.com/ImPanick/pantheon/pull/7"}))
    assert sent["url"] == "https://api.github.com/repos/ImPanick/pantheon/pulls"
    assert sent["json"] == {"title": "Fix the footer", "body": "Why.", "head": "feature/footer", "base": "dev"}
    assert sent["headers"]["Authorization"] == "Bearer tok-123"
    assert got["exit_code"] == 0 and got["number"] == 7 and got["url"].endswith("/pull/7")


def test_a_merge_request_opens_on_gitlab(monkeypatch):
    got, sent = _open(monkeypatch, "https://gitlab.com/group/app.git",
                      _Response(201, {"iid": 3, "web_url": "https://gitlab.com/group/app/-/merge_requests/3"}),
                      base="main")
    assert sent["url"] == "https://gitlab.com/api/v4/projects/group%2Fapp/merge_requests"
    assert sent["json"]["source_branch"] == "feature/footer" and sent["json"]["target_branch"] == "main"
    assert got["output"].startswith("Merge request !3 opened")


def test_a_refusal_says_why_and_never_shows_the_token(monkeypatch):
    got, _ = _open(monkeypatch, "https://github.com/ImPanick/pantheon",
                   _Response(422, {"message": "Validation Failed tok-123",
                                   "errors": [{"message": "No commits between dev and feature/footer"}]}))
    assert got["exit_code"] == 1 and "No commits between" in got["error"]
    assert "tok-123" not in got["error"]


# The owner's next trace, on a model with no vision: told it could see, it
# planned heredocs typed blind into the desktop's terminal, and read the
# coding rules as offering write tools the turn did not have.

def test_the_coding_rules_name_no_write_tool_the_turn_lacks_and_never_send_it_to_the_screen():
    import src.agent_loop as al
    reading = al.prune_rules_to_available_tools(
        al.COMPUTER_USE_CODING_RULES, {"read_file", "grep", "glob", "ls", "computer"})
    assert "write_file" not in reading and "apply_patch" not in reading
    assert "- Never type a file or a command into the screen." in reading
    full = al.prune_rules_to_available_tools(
        al.COMPUTER_USE_CODING_RULES, {"read_file", "write_file", "edit_file", "apply_patch", "bash"})
    assert "`apply_patch`, `edit_file` or `write_file`" in full


def test_a_model_that_cannot_see_checks_by_text_and_says_so():
    import src.agent_loop as al
    rule = al.COMPUTER_USE_NO_VISION_RULE
    assert "`bash`" in rule and "curl" in rule and "text only" in rule
    assert "`computer`" not in rule


def test_a_refused_picture_turns_the_screen_check_into_a_text_check():
    import src.agent_loop as al
    sent = [{"role": "system", "content": "rules" + al.COMPUTER_USE_VERIFY_RULE},
            {"role": "user", "content": al.COMPUTER_USE_VERIFY_RULE}]
    after = al._rules_for_a_model_that_cannot_see(sent)
    assert al.COMPUTER_USE_VERIFY_RULE not in after[0]["content"]
    assert after[0]["content"].endswith(al.COMPUTER_USE_NO_VISION_RULE)
    assert after[1] is sent[1], "only the system prompt is rewritten"
