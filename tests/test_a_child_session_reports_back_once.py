# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code chat's child sessions (`code-ide` P9, `B2329`).

The plan: "Background child sessions (general, explore) on Apollo phase 5's
fleet engine, one implementation ... Tests: ... a child session reports back
once." Driven over a temp database with the real fleet (`src/apollo/fleet.py`),
real written leads (`goal_lead`), real hires and the real report path
(`runs.report_landed`), as a child's run landing calls it.
"""
from types import SimpleNamespace

import json
import subprocess

import pytest

from src import code_children as CC
from src.apollo import fleet as F
from src.apollo import runs
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ADA, BEA = "ada", "bea"
CHAT, OTHER_CHAT = "chat-ada-1", "chat-bea-1"
PROJECT = "/home/ada/projects/shop"
LOCAL = "http://localhost:8080/v1/chat/completions"


@pytest.fixture
def chats(monkeypatch):
    """Two people's chats, on a local model."""
    known = {
        CHAT: SimpleNamespace(id=CHAT, owner=ADA, name="Fix the cart", endpoint_url=LOCAL, model="qwen-local"),
        OTHER_CHAT: SimpleNamespace(id=OTHER_CHAT, owner=BEA, name="Bea's", endpoint_url=LOCAL, model="m"),
    }
    mgr = SimpleNamespace(get_session=lambda sid: known.get(sid))
    monkeypatch.setattr("src.ai_interaction.get_session_manager", lambda: mgr)
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    return known


@pytest.fixture
def db(apollo_db, chats):
    d = apollo_db()
    yield d
    d.close()


def _start(db, *, agent="explore", what="find the auth checks", owner=ADA, chat=CHAT,
           disabled=(), workspace=PROJECT):
    child, run, why = CC.hand_off(db, owner, chat, agent=agent, description=what,
                                  prompt=f"{what}, with file and line.", workspace=workspace,
                                  disabled=disabled)
    db.commit()
    return child, run, why


def _kit(db, child):
    """What the child's lead runs with: its own kit cut to its ceiling."""
    from src.agents.catalogue import get_agent
    m = get_agent(ADA, child.lead_agent)
    tools, _n, _a, _al = F.narrow(m.tools, [], [], [], F.ceiling_for(db, child.id))
    return set(tools), m


def _land(db, child, answer):
    """The child's run lands, as the scheduler reports it."""
    from core.database import ScheduledTask
    from src.agents import hires as H
    sched = db.query(ScheduledTask).filter(ScheduledTask.id.in_(H.task_ids_of(db, child.hire_id))).first()
    started = []
    line = runs.report_landed(db, sched, None, answer, endpoint_url=LOCAL, start=started.append)
    return line, started


# ── on the fleet ───────────────────────────────────────────────────────────

def test_a_sub_task_is_a_child_on_the_fleet_under_the_chats_own_goal(db):
    child, run, why = _start(db)
    goal = CC.goal_of(db, ADA, CHAT)
    assert goal is not None and goal.kind == "code" and goal.session_id == CHAT
    assert child.parent_id == goal.id and child.title == "Explore: find the auth checks"
    assert F.link_of(db, child.id).via == "delegate"
    # The chat leads its goal: it stays working, so the fleet never runs it.
    assert goal.state == "working"
    assert run and not why
    from core.database import ScheduledTask
    st = db.query(ScheduledTask).filter(ScheduledTask.id == run).first()
    assert (st.endpoint_url, st.model) == (LOCAL, "qwen-local")      # the chat's own model


def test_explore_reads_and_never_writes_or_runs(db):
    child, _run, _why = _start(db, agent="explore")
    tools, m = _kit(db, child)
    assert {"read_file", "grep", "glob", "ls"} <= tools
    assert not tools & {"write_file", "edit_file", "apply_patch", "bash", "git"}


def test_general_edits_and_runs_each_asked_about_as_the_chats_are(db, monkeypatch):
    """A written lead's work effects are `allow` in its table, which hands each
    write and command to the person's trust rung, as the chat's own are; where
    the shell and file tools don't run in the person's workstation, every one
    of them asks (`goal_lead.held_now`, Apollo's goal-run wave)."""
    from src.apollo.goal_lead import held_now
    child, _run, _why = _start(db, agent="general", what="rename the cart total")
    tools, m = _kit(db, child)
    assert {"write_file", "edit_file", "bash"} <= tools
    assert m.effects.get("read_workspace") == "allow"
    monkeypatch.setattr("src.workstation_access.routes_tools", lambda owner: False)
    held = held_now(ADA, child.lead_agent, m.effects)
    assert held.get("write_workspace") == "ask" and held.get("execute_code") == "ask"
    monkeypatch.setattr("src.workstation_access.routes_tools", lambda owner: True)
    held = held_now(ADA, child.lead_agent, m.effects)
    assert held.get("write_workspace") == m.effects.get("write_workspace") != "never"


def test_a_child_never_gets_a_tool_the_chat_had_switched_off(db):
    child, _run, _why = _start(db, agent="general", what="run the tests", disabled={"bash", "git"})
    tools, _m = _kit(db, child)
    assert "bash" not in tools and "git" not in tools and "write_file" in tools


def test_the_child_works_in_the_chats_project_and_so_does_its_own_child(db):
    child, _run, _why = _start(db, agent="general", what="split the module")
    assert CC.workspace_for_hire(db, child.hire_id) == PROJECT
    grandchild = F.hand_off(db, ADA, child, from_agent=child.lead_agent, to_agent=None,
                            brief="Read the tests first", lead={"name": "Reader", "tools": ["read_file"]})
    run, _why = runs.prepare(db, ADA, grandchild)
    db.commit()
    assert run and CC.workspace_for_hire(db, grandchild.hire_id) == PROJECT
    assert CC.workspace_for_hire(db, "no-such-hire") is None


# ── reporting back, once ───────────────────────────────────────────────────

def test_a_child_session_reports_back_once(db):
    child, _run, _why = _start(db)
    line, started = _land(db, child, "Looked.\n\n## Report\nThree checks: routes/a.py:10, b.py:4, c.py:9.")
    db.commit()
    assert child.state == "done" and started == []       # nothing runs for the chat's goal
    assert line is None                                    # no line in Apollo's chat for it
    assert CC.waiting_reports(db, ADA, CHAT) == 1
    first = CC.context_messages_now(ADA, CHAT)
    assert len(first) == 1
    msg = first[0]
    assert "Three checks: routes/a.py:10" in msg["content"]
    assert (msg.get("metadata") or {}).get("trusted") is False          # another agent's words
    assert CC.context_messages_now(ADA, CHAT) == []                       # once
    assert CC.waiting_reports(db, ADA, CHAT) == 0
    db.expire_all()
    assert CC.goal_of(db, ADA, CHAT).state == "done"


def test_two_children_each_report_once_and_the_first_starts_nothing(db):
    a, _r, _w = _start(db, what="find the auth checks")
    b, _r, _w = _start(db, what="find the cart routes")
    _line, started = _land(db, a, "## Report\nAuth is in routes/a.py.")
    db.commit()
    assert started == [] and b.state == "working"
    got = CC.context_messages_now(ADA, CHAT)
    assert len(got) == 1 and "routes/a.py" in got[0]["content"]
    _line, started = _land(db, b, "## Report\nThe cart is in routes/cart.py.")
    db.commit()
    got = CC.context_messages_now(ADA, CHAT)
    assert len(got) == 1 and "routes/cart.py" in got[0]["content"] and started == []


def test_a_chat_that_never_handed_work_on_reads_nothing(db):
    assert CC.context_messages_now(ADA, "chat-with-no-children") == []
    assert CC.children(db, ADA, CHAT) == []


# ── the fleet's limits, and whose chat ─────────────────────────────────────

def test_the_fleets_fan_out_limit_holds(db):
    for i in range(F.MAX_CHILDREN):
        _start(db, what=f"part {i}")
    with pytest.raises(CC.ChildRefused) as e:
        _start(db, what="one too many")
    assert e.value.status == 409 and str(F.MAX_CHILDREN) in e.value.sentence


def test_another_persons_chat_is_not_found(db):
    with pytest.raises(CC.ChildRefused) as e:
        _start(db, owner=ADA, chat=OTHER_CHAT)
    assert e.value.status == 404
    _start(db)
    assert CC.children(db, BEA, CHAT) == []
    assert CC.context_messages_now(BEA, CHAT) == []


def test_a_sub_task_needs_a_description_a_prompt_and_a_known_kind(db):
    with pytest.raises(CC.ChildRefused):
        CC.hand_off(db, ADA, CHAT, agent="hacker", description="x", prompt="y", workspace=None)
    with pytest.raises(CC.ChildRefused):
        CC.hand_off(db, ADA, CHAT, agent="explore", description="", prompt="y", workspace=None)
    with pytest.raises(CC.ChildRefused):
        CC.hand_off(db, ADA, CHAT, agent="explore", description="x", prompt="  ", workspace=None)


# ── the tool ───────────────────────────────────────────────────────────────

def test_the_tool_starts_a_run_lists_and_waits_for_the_report(db, monkeypatch):
    import asyncio
    started = []

    async def start(run):
        started.append(run)
        return True

    out = asyncio.run(CC.run_subtask(json.dumps({"action": "start", "agent": "explore",
                                                 "description": "find the auth checks",
                                                 "prompt": "Where is auth checked?"}),
                                     owner=ADA, session_id=CHAT, station_workspace=PROJECT,
                                     disabled_tools=set(), start=start))
    assert out["exit_code"] == 0 and "Explore: find the auth checks" in out["output"] and len(started) == 1
    listed = asyncio.run(CC.run_subtask('{"action": "list"}', owner=ADA, session_id=CHAT))
    assert "Explore · " not in listed["output"] and "find the auth checks — Working" in listed["output"]
    db.expire_all()
    (child,) = F.children(db, ADA, CC.goal_of(db, ADA, CHAT))
    _land(db, child, "## Report\nIn routes/auth.py.")
    db.commit()
    waited = asyncio.run(CC.run_subtask('{"action": "wait", "seconds": 1}', owner=ADA, session_id=CHAT))
    assert "In routes/auth.py." in waited["output"] and waited["reports"] == 1
    assert CC.context_messages_now(ADA, CHAT) == []          # handed over once, by wait


def test_the_tool_refuses_without_a_chat_and_on_bad_input(db):
    import asyncio
    assert asyncio.run(CC.run_subtask("{}", owner=None, session_id=CHAT))["exit_code"] == 1
    bad = asyncio.run(CC.run_subtask("not json", owner=ADA, session_id=CHAT))
    assert bad["exit_code"] == 1 and "JSON" in bad["error"]
    odd = asyncio.run(CC.run_subtask('{"action": "explode"}', owner=ADA, session_id=CHAT))
    assert odd["exit_code"] == 1


def test_the_tool_is_asked_about_as_a_write_and_its_reports_are_untrusted():
    from src.tool_capabilities import ResultIntegrity, ToolEffect, capabilities_for_action, capabilities_for_tool as capabilities_for
    assert capabilities_for("subtask").result_integrity == ResultIntegrity.EXTERNAL_UNTRUSTED
    start = capabilities_for_action("subtask", '{"action": "start", "agent": "general"}')
    assert ToolEffect.WRITE_PRIVATE in start.effects
    for read in ('{"action": "list"}', '{"action": "wait"}'):
        assert ToolEffect.WRITE_PRIVATE not in capabilities_for_action("subtask", read).effects


def test_the_tool_is_in_both_channels_and_dispatched_by_name():
    from src.agent_loop import TOOL_SECTIONS as TOOL_DOCS
    from src.agent_tools import TOOL_HANDLERS, TOOL_TAGS
    from src.tool_index import BUILTIN_TOOL_DESCRIPTIONS
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS, function_call_to_tool_block
    assert "subtask" in TOOL_HANDLERS and "subtask" in TOOL_TAGS and "subtask" in TOOL_DOCS
    assert "subtask" in BUILTIN_TOOL_DESCRIPTIONS
    assert any(s["function"]["name"] == "subtask" for s in FUNCTION_TOOL_SCHEMAS)
    block = function_call_to_tool_block("subtask", json.dumps({"action": "wait", "seconds": 5}))
    assert json.loads(block.content) == {"action": "wait", "seconds": 5}


def test_the_chats_turn_is_handed_the_reports_beside_its_other_context():
    import inspect
    from src import agent_loop
    src = inspect.getsource(agent_loop)
    assert "code_children.context_messages(owner, session_id)" in src
    assert "child_reports=_child_reports" in src


# ── the route ──────────────────────────────────────────────────────────────

def test_the_route_lists_the_callers_own_childrens_only(db, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.code_routes as code_routes
    _start(db)
    who = {"user": ADA}
    monkeypatch.setattr(code_routes, "require_user", lambda request: who["user"])
    app = FastAPI()
    app.include_router(code_routes.setup_code_routes())
    c = TestClient(app)
    got = c.get(f"/api/code/children?session={CHAT}").json()
    assert [k["description"] for k in got["children"]] == ["find the auth checks"]
    assert got["children"][0]["agent"] == "explore" and got["reports"] == 0
    who["user"] = BEA
    assert c.get(f"/api/code/children?session={CHAT}").status_code == 404
    assert c.get("/api/code/children").status_code == 400


# ── the strip ──────────────────────────────────────────────────────────────

def test_the_strip_says_where_each_child_stands():
    script = r"""
import { childLine, anyOpen, reportsWords, chatHref, HAND_OVER_MESSAGE } from './static/js/codeChildren.js';
const out = {
  working: childLine({agent: 'explore', description: 'find auth', state: 'working', state_words: 'Working'}),
  needs: childLine({agent: 'general', description: 'fix it', state: 'needs_you', state_words: 'Needs you', question: 'Run the migration?'}),
  done: childLine({agent: 'general', description: 'fix it', state: 'done', state_words: 'Done', outcome: 'Fixed.'}),
  open: anyOpen([{state: 'done'}, {state: 'waiting'}]),
  closed: anyOpen([{state: 'done'}, {state: 'needs_you'}]),
  one: reportsWords(1), three: reportsWords(3), none: reportsWords(0),
  href: chatHref('abc 1'), nohref: chatHref(''), msg: HAND_OVER_MESSAGE,
};
console.log(JSON.stringify(out));
"""
    got = json.loads(subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True,
                                    text=True, check=True, cwd=".").stdout)
    assert got["working"] == "Explore · find auth — Working"
    assert got["needs"] == "General · fix it — Needs you: Run the migration?"
    assert got["done"] == "General · fix it — Done: Fixed."
    assert got["open"] is True and got["closed"] is False
    assert got["one"] == "Hand the report to the agent" and got["three"] == "Hand 3 reports to the agent"
    assert got["none"] == "" and got["href"] == "/#abc%201" and got["nohref"] == ""
    assert "reported back" in got["msg"]
