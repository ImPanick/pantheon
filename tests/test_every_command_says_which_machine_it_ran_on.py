# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2502`. Every command says which machine it ran on, and an admin can keep
commands off Pantheon's own machine.

A `bash` or `python` card that ran in the workstation said so (`P20-03`); one
that ran on the machine Pantheon runs on said nothing. Now that card carries
`ran_on: "pantheon"` and draws a quiet *Pantheon server* label, live and after a
reload, and the tool's own result is unchanged.

`agent_commands_only_in_workstation` (off by default) refuses `bash`,
`python`, `shell_with_login` and `git` whenever the call would run on
Pantheon's machine, for an admin too; in the workstation they run as before.
The agent cannot switch it off.

Driven (`Law 20`): the real dispatcher, the real host shell, the real
workstation daemon and the real card under node.
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest

from src import command_place as cp
from tests.test_the_agents_hands_are_in_the_workstation import (  # noqa: F401 — fixtures
    _call, _home, _node, _on, card_sandbox, node_only, people, settings, ws,
)

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def here(tmp_path):
    d = tmp_path / "here"
    d.mkdir()
    return Path(os.path.realpath(d))


# ── the card says where ──────────────────────────────────────────────────────


def test_a_command_that_ran_here_is_marked_for_its_card(people, settings, here):
    _, r = _call("bash", "echo hi", "boss", workspace=str(here))
    assert r["exit_code"] == 0 and "ran_in" not in r and "ran_on" not in r, r
    assert cp.ran_on_fields("bash", r) == {"ran_on": "pantheon"}


def test_what_did_not_run_here_is_not_marked():
    assert cp.ran_on_fields("bash", {"stdout": "", "ran_in": "workstation"}) == {}
    assert cp.ran_on_fields("bash", {"error": "refused", "exit_code": 1}) == {}
    assert cp.ran_on_fields("bash", {"stdout": "", "blocked": True}) == {}
    assert cp.ran_on_fields("read_file", {"stdout": "x"}) == {}


def test_the_live_card_and_the_reloaded_one_carry_it():
    src = (ROOT / "src" / "agent_loop.py").read_text(encoding="utf-8")
    assert src.count("_command_place.ran_on_fields(block.tool_type, result)") == 2
    assert "ranOn: json.ran_on" in (ROOT / "static" / "js" / "agentTurn.js").read_text()
    assert "ranOn: ev.ran_on" in (ROOT / "static" / "js" / "chatRenderer.js").read_text()


@node_only
def test_the_card_draws_pantheon_server(card_sandbox):
    out = _node(card_sandbox, """
        console.log(JSON.stringify({
          here: thread.agentThreadNodeHtml({ tool: 'bash', state: 'done', ok: true, ranOn: 'pantheon' }),
          there: thread.agentThreadNodeHtml({ tool: 'bash', state: 'done', ok: true,
                                              ranIn: 'workstation', ranOn: 'pantheon' }),
          plain: thread.agentThreadNodeHtml({ tool: 'bash', state: 'done', ok: true }),
          bought: thread.agentThreadNodeHtml({ tool: 'bash', state: 'done', ok: true, ranOn: true }),
        }));
    """)
    assert ">Pantheon server</span>" in out["here"]
    assert "Pantheon server" not in out["there"] and "workstation</span>" in out["there"]
    assert "agent-thread-where" not in out["plain"]
    assert "agent-thread-where" not in out["bought"], "only the exact string earns the label"


# ── commands only in a workstation ───────────────────────────────────────────


@pytest.mark.parametrize("tool, content", [
    ("bash", "touch {f}"),
    ("python", "open({f!r}, 'w').write('x')"),
])
def test_with_the_switch_on_a_command_here_is_not_run_even_for_an_admin(
        people, settings, here, tool, content):
    settings[cp.SETTING] = True
    desc, r = _call(tool, content.format(f=str(here / "ran.txt")), "boss", workspace=str(here))
    assert desc == f"{tool}: NOT RUN"
    assert r["exit_code"] == 1 and r["blocked"] is True and r["policy"] == cp.SETTING, r
    assert "only in a workstation" in r["error"]
    assert not (here / "ran.txt").exists(), "nothing ran"


@pytest.mark.parametrize("tool", ["git", "shell_with_login"])
def test_git_and_the_signed_in_shell_are_held_too(people, settings, here, tool):
    settings[cp.SETTING] = True
    desc, r = _call(tool, '{"action": "status", "command": "true"}', "boss",
                    workspace=str(here))
    assert desc == f"{tool}: NOT RUN" and r["policy"] == cp.SETTING, r


def test_with_the_switch_off_a_command_here_runs_as_before(people, settings, here):
    _, r = _call("bash", f"touch {here / 'ran.txt'}", "boss", workspace=str(here))
    assert r["exit_code"] == 0, r
    assert (here / "ran.txt").exists()


def test_in_the_workstation_commands_run_with_the_switch_on(ws, settings, people):
    _on(settings, ws, **{cp.SETTING: True})
    _, r = _call("bash", "echo hi", "ann")
    assert r["exit_code"] == 0 and r["ran_in"] == "workstation", r


# ── the admin's switch ───────────────────────────────────────────────────────


def test_it_ships_off_and_the_agent_cannot_move_it():
    from src.agent_tools import admin_tools
    from src.settings import DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS[cp.SETTING] is False
    assert cp.SETTING in admin_tools._SELF_RESTRAINT_KEYS
    assert admin_tools._SELF_RESTRAINT_WHERE[cp.SETTING] == (
        "Workstation", "Agent commands only in a workstation", "ws-commands-only")


def test_the_panel_shows_and_saves_it():
    html = (ROOT / "static" / "index.html").read_text(encoding="utf-8")
    js = (ROOT / "static" / "js" / "workstation.js").read_text(encoding="utf-8")
    assert 'id="ws-commands-only"' in html
    assert "onChange('ws-commands-only', 'agent_commands_only_in_workstation'" in js
    assert "settings.commands_only === true" in js
    src = (ROOT / "src" / "workstation_access.py").read_text(encoding="utf-8")
    assert '"commands_only": _bool("agent_commands_only_in_workstation", False)' in src
