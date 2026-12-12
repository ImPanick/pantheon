# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P22 — a coding or devops turn works through the tools, and the
workstation's screen only for what needs eyes.

The owner, testing the Code page with Computer Use on: *"The agent in the IDE
right now is trying to drive this entire dev-ops cycle in the VM using
screenshots..."* The cause: with Computer Use on, `computer` is offered on
every turn and `COMPUTER_USE_RULES` tells the model to *"Work screen-first"*,
and nothing on a coding turn — not the Code page's workspace rules, not the
`code` tool's description — said otherwise. Pinned:

  * a Code page turn (any workspace turn) and a request to build, fix, test,
    commit or deploy get `COMPUTER_USE_CODING_RULES`: files through the file
    tools, commands through `bash`, the Code page through `code`, and
    `computer` only for checks that need eyes; the screen-first procedure is
    not in front of the model;
  * when both `code` and `computer` are offered, the rules send coding work to
    `code` and `bash` and keep `computer` for looking;
  * a turn without `code` loses that one line and keeps the rest;
  * a request that is not coding (order on a web page, change a setting)
    keeps the screen-first rules the owner chose for Computer Use;
  * Computer Use off: neither block;
  * then, the owner: *"if the model has vision capabilities it should drive
    the VM next and ensure whatever is being built meets specification"*. A
    model that is sent pictures (`tool_result_images.sees_images`, read from
    the endpoint's own capability answer, not a list here) is told to open
    what it built and check it against each requirement, fixing and looking
    again; one that is not is told to verify in text and say the visual check
    was skipped. The loop asks once per route model and run, and only with
    Computer Use on.
"""
import inspect

import src.agent_loop as al
from src.agent_loop import (
    COMPUTER_USE_CODING_RULES, COMPUTER_USE_NO_VISION_RULE, COMPUTER_USE_RULES,
    COMPUTER_USE_VERIFY_RULE, _build_system_prompt, _turn_is_coding_work,
)

SCREEN_FIRST = "Work screen-first"
CODING = "AND THIS IS CODING WORK"
TOOLS = {"computer", "code", "bash", "read_file", "apply_patch", "edit_file", "write_file"}


def _prompt(text, *, tools=TOOLS, workspace=None, computer_use=True, sees=True):
    msgs, _ = _build_system_prompt([{"role": "user", "content": text}], "m", None, None,
                                   owner=None, relevant_tools=set(tools), workspace=workspace,
                                   computer_use=computer_use, model_sees=sees)
    return "\n".join(str(m.get("content")) for m in msgs if m.get("role") == "system")


def test_coding_and_devops_requests_are_read_as_coding_work():
    for text in ("build the landing page, run the tests and deploy it with docker compose",
                 "fix the failing test in the repo", "commit and push the branch",
                 "rebuild the container and redeploy to staging", "run pytest"):
        assert _turn_is_coding_work([{"role": "user", "content": text}]), text
    # Any turn in a project is coding work, whatever its words.
    assert _turn_is_coding_work([{"role": "user", "content": "keep going"}], "/home/me/site")
    for text in ("order me a pizza on the restaurant's site", "turn on dark mode in Firefox",
                 "what is on my screen?"):
        assert not _turn_is_coding_work([{"role": "user", "content": text}]), text


def test_a_coding_goal_picks_the_code_tool_and_bash_over_screenshots():
    text = _prompt("build the Keystone site, test it and deploy it on the VM")
    assert CODING in text and SCREEN_FIRST not in text
    rules = text[text.index(CODING):]
    assert "`code`" in rules and "`bash`" in rules and "`apply_patch`" in rules
    # The screen is for looking, and says so.
    look = next(line for line in rules.splitlines() if line.startswith("- `computer`"))
    assert "only for what needs eyes" in look
    assert "never from a screenshot of a terminal" in rules
    assert "Never type a file or a command into the screen" in rules


def test_a_code_page_turn_gets_the_coding_rules_whatever_it_says():
    text = _prompt("ok continue", workspace="/home/me/keystone")
    assert CODING in text and SCREEN_FIRST not in text
    assert "## Workspace coding mode" in text


def test_without_the_code_tool_its_line_goes_and_the_rest_stays():
    text = _prompt("fix the bug and run the tests", tools=TOOLS - {"code"})
    assert CODING in text
    rules = text[text.index(CODING):]
    assert "Code page and its projects" not in rules
    assert "`bash`" in rules and "only for what needs eyes" in rules


def test_a_screen_task_keeps_the_screen_first_rules():
    text = _prompt("open the restaurant's site in Firefox and order a pizza")
    assert SCREEN_FIRST in text and CODING not in text


def test_computer_use_off_neither_block():
    text = _prompt("build the site and deploy it", computer_use=False)
    assert CODING not in text and SCREEN_FIRST not in text


def test_both_blocks_say_what_still_asks():
    for block in (COMPUTER_USE_RULES, COMPUTER_USE_CODING_RULES):
        assert "deletes or overwrites files still asks" in block


def test_a_model_that_sees_checks_what_it_built_on_the_screen():
    text = _prompt("build the Keystone site and deploy it", sees=True)
    assert COMPUTER_USE_VERIFY_RULE.strip() in text
    assert COMPUTER_USE_NO_VISION_RULE.strip() not in text
    # After the build, against the ask, and back to fixing when it falls short.
    rule = COMPUTER_USE_VERIFY_RULE
    assert "once it is built and its checks pass" in rule
    assert "each requirement and acceptance criterion" in rule
    assert "Fix anything that falls short" in rule and "look again" in rule
    # It comes after the tools, not instead of them.
    assert text.index(CODING) < text.index("Then look at it.")


def test_a_model_that_does_not_see_skips_the_check_and_says_so():
    text = _prompt("build the Keystone site and deploy it", sees=False)
    # `B2544`: the rule as this turn's tools leave it (a line naming a tool
    # the turn lacks is dropped).
    from src.agent_loop import prune_rules_to_available_tools
    import re as _re
    assert prune_rules_to_available_tools(COMPUTER_USE_NO_VISION_RULE, set(_re.findall(r"`(\w+)`", text))).strip() in text \
        or ("Then check it in the workstation in words." in text and "visual check was text only" in text)
    assert "Then look at it." not in text
    assert "the visual check was text only, because this model can't see images" in COMPUTER_USE_NO_VISION_RULE


def test_a_screen_task_gets_neither_check_line():
    for sees in (True, False):
        text = _prompt("order a pizza on the restaurant's site in Firefox", sees=sees)
        assert "Then look at it." not in text and "no visual check" not in text


def test_the_loop_reads_vision_from_the_models_own_answer_once_per_route():
    source = inspect.getsource(al.stream_agent_loop)
    # The one rule for sending a model pictures, asked off the event loop,
    # only with Computer Use on, cached per (endpoint, model).
    assert "tool_result_images.sees_images, candidate_model, candidate_url" in source
    assert "if _workstation_lift:" in source and "_route_sees_cache[_sees_key]" in source
    assert "model_sees=_route_sees" in source
    from src import tool_result_images
    body = inspect.getsource(tool_result_images.sees_images)
    assert "vision_answer(" in body   # the endpoint's own capability answer first
