# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's board lets the person talk to each worker on a goal, and says what
each one's model is doing right now.

The owner (2026-12-04): "I also want to be able to open and talk to the worker
model that was just spawned too", and to see "everything that's going on at
all times, live SITREP's etc.. and not have to bog their machine down by
asking 'what's the status?'".

Each row of the board's team has a Talk button that opens that member's own
chat beside the board (`popOutTaskChat`), and a working member's row says
what its model is doing, from its run (`GET …/team` gives each its `now`).
Under node.
"""
from __future__ import annotations

import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402
import test_apollos_board_ticks_the_plan_follows_the_run_and_stops_js as board_js  # noqa: E402

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_STUBS = dict(board_js._STUBS)
_STUBS["apolloTaskChat.js"] = (
    "import { document, log } from './shim.js';\n"
    "export function createTaskChat(id) {\n"
    "  const el = document.createElement('section'); el.className = 'tc-stub';\n"
    "  return { el, taskId: String(id), destroy() { el.remove(); } };\n"
    "}\n"
    "export function popOutTaskChat(id, opts) { log.calls.push({ popOut: id, title: opts && opts.title }); }\n"
)

_WORKING = ("const TEAM = { ...HANDED, members: HANDED.members.map((m) => m.id === 'c1'\n"
            "  ? { ...m, now: { kind: 'writing', tokens: 170, quiet_seconds: 2 } } : m) };\n")


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("apollotalk"), board_js.DECK, board_js._SHIM, _STUBS)


def test_a_working_members_step_says_what_its_model_is_doing(box):
    o = _run(box, board_js._MODEL + _WORKING, """
        const steps = M.planSteps(TEAM);
        const idle = M.planSteps({ members: [{ ...TEAM.members[0], now: { kind: 'writing', tokens: 9 } }] });
        out({ now: steps.map((s) => s.now), idle: idle[0].now });
    """)
    assert o["now"] == ["", "Writing: 170 tokens"]
    assert o["idle"] == "", "a member that isn't working says nothing of a model"


def test_each_member_on_the_team_can_be_talked_to_and_shows_its_model_live(box):
    o = _run(box, board_js._PREAMBLE + _WORKING, """
        server.tasks = [GOAL]; server.team = TEAM;
        D.mountDeck();
        await D.openGoal('g1');
        await settle();
        const team = section('Team');
        const rows = team.querySelectorAll('.apo-step');
        const o = {
          now: texts(team, '.apo-step-now'),
          talk: rows.map((r) => r.querySelector('.apo-step-talk').getAttribute('aria-label')),
        };
        rows[1].querySelector('.apo-step-talk').click();
        o.popped = log.calls.filter((c) => c.popOut);
        D.unmountDeck();
        out(o);
    """)
    assert o["now"] == ["Writing: 170 tokens."]
    assert o["talk"] == ["Talk to Ops lead about Install Docker",
                         "Talk to Workstation operator about Run apt and install docker.io"]
    assert o["popped"] == [{"popOut": "c1", "title": "Run apt and install docker.io"}]
