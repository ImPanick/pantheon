# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner's Keystone run in Code (2026-12-07).

An Apollo goal lead in the Code chat, Build mode, Until done on: its
`todowrite` was refused as outside the agent's tools, and the run stopped
after one pass at "Allow this task to continue?". He wants the IDE to run on
by itself and ask only before what can't be undone."""
from pathlib import Path

from src.apollo.goal_lead import DEFAULT_TOOLS
from src.tool_policy import ToolPolicy

ROOT = Path(__file__).resolve().parents[1]


def test_a_goal_leads_kit_keeps_its_task_list():
    policy = ToolPolicy(allowed_tools=frozenset(DEFAULT_TOOLS), allowed_owner="this agent's")
    assert "todowrite" not in DEFAULT_TOOLS
    assert not policy.blocks("todowrite")
    assert "todowrite" in policy.selection()


def test_a_list_that_cannot_plan_or_write_still_refuses_it():
    policy = ToolPolicy(allowed_tools=frozenset({"web_search", "read_file"}), allowed_owner="this agent's")
    assert policy.blocks("todowrite")
    assert policy.selection() == frozenset({"web_search", "read_file"})


def test_a_workflow_steps_own_pick_stays_its_pick():
    policy = ToolPolicy(allowed_tools=frozenset({"edit_file"}))
    assert policy.blocks("todowrite")
    assert policy.selection() == frozenset({"edit_file"})


def test_a_summoned_lead_keeps_its_task_list():
    from src.agents.summon import Summoned
    lead = Summoned(agent_id="goal-1", name="Ops lead", tools=list(DEFAULT_TOOLS),
                    ask_effects=frozenset(), never_effects=frozenset())
    policy = lead.policy(ToolPolicy())
    assert not policy.blocks("todowrite")
    assert policy.blocks("send_email")


def test_a_person_who_turned_it_off_still_has_it_off():
    policy = ToolPolicy(allowed_tools=frozenset(DEFAULT_TOOLS), allowed_owner="this agent's",
                        disabled_tools=frozenset({"todowrite"}))
    assert policy.blocks("todowrite")


def test_plan_mode_keeps_a_task_list_and_still_writes_nothing():
    from src.tool_security import plan_mode_disabled_tools
    off = plan_mode_disabled_tools()
    assert "todowrite" not in off
    assert {"write_file", "edit_file", "apply_patch"} <= off


def test_until_done_offers_this_chats_auto_in_the_servers_words():
    js = (ROOT / "static/js/codeChat.js").read_text(encoding="utf-8")
    assert "if (_chain.on && !own) _offerAuto(_sid);" in js
    body = js[js.index("async function _offerAuto"):js.index("/** After a run in a chain")]
    assert "got.auto || !got.may_set || !got.warning_id" in body
    assert "accept_warning: got.warning_id" in body
    assert "got.proceed_label" in body and "got.keep_asking_label" in body and "got.warning" in body
    # Only Proceed turns it on.
    assert body.index("go.addEventListener") > body.index("keep.addEventListener")
    assert body.count("method: 'POST'") == 1
