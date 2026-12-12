# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every agent the person has, in the Code window (`code-ide` P11, `B2331`).

The plan: the Code chat's picker adds the person's approved saved agents and
the leads of their open Apollo goals, each cut to the chat's ceiling; `subtask`
takes a saved agent; a goal can be bound to a project so its leads' writes are
checkpoints the window reviews and undoes; a strip says who is working where,
and the reload line and the review pane name the agent that made a change.

Driven over a temp database and a temp data folder with the real catalogue,
the real fleet and real written leads, and over a real git in a temp folder
standing in for the workstation.
"""
from types import SimpleNamespace

import asyncio
import json
import os
import shutil
import subprocess

import pytest

from src import code_checkpoints as C
from src import code_children as CC
from src import code_presence as CP
from src.apollo import fleet as F
from src.apollo import goal_lead as GL
from src.apollo import runs
from src.apollo import tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ADA, BEA = "ada", "bea"
CHAT = "chat-ada-1"
PROJECT = "/home/ada/projects/shop"
LOCAL = "http://localhost:8080/v1/chat/completions"
SHIPPED = "api-designer"


@pytest.fixture
def data(tmp_path, monkeypatch):
    from src import constants
    monkeypatch.setattr(constants, "DATA_DIR", str(tmp_path))
    return tmp_path


@pytest.fixture
def chats(monkeypatch):
    known = {CHAT: SimpleNamespace(id=CHAT, owner=ADA, name="Fix the cart", endpoint_url=LOCAL, model="qwen-local")}
    mgr = SimpleNamespace(get_session=lambda sid: known.get(sid))
    monkeypatch.setattr("src.ai_interaction.get_session_manager", lambda: mgr)
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    return known


@pytest.fixture
def db(apollo_db, chats, data):
    d = apollo_db()
    yield d
    d.close()


def _goal(db, owner=ADA, title="Make checkout faster"):
    goal = T.create(db, owner, title=title, started_by="person",
                    lead={"name": "Checkout lead", "role": "Leads the checkout work.",
                          "tools": ["read_file", "write_file", "edit_file", "bash"]})
    db.commit()
    return goal


def _agent_file(root, agent_id, name):
    src = open(os.path.join("library", "pantheon", "agents", SHIPPED, "AGENT.md")).read()
    text = src.replace(f"id: {SHIPPED}", f"id: {agent_id}", 1).replace("name: API Designer", f"name: {name}", 1)
    os.makedirs(os.path.join(root, agent_id), exist_ok=True)
    with open(os.path.join(root, agent_id, "AGENT.md"), "w") as f:
        f.write(text)


# ── summoned into the chat: cut to its ceiling ────────────────────────────

def test_a_saved_agent_summoned_in_the_code_chat_holds_no_tool_the_chat_lacks():
    from src.agents.summon import Summoned
    from src.tool_policy import ToolPolicy
    agent = Summoned(agent_id=SHIPPED, name="API Designer", tools=["read_file", "write_file", "bash"],
                     ask_effects=frozenset({"write_workspace"}), never_effects=frozenset({"destructive"}))
    chat = ToolPolicy(allowed_tools=frozenset({"read_file", "write_file"}),
                      ask_effects=frozenset({"execute_code"}), never_effects=frozenset({"network_egress"}))
    got = agent.policy(chat)
    assert got.allowed_tools == frozenset({"read_file", "write_file"})        # bash: the chat lacks it
    assert got.never_effects == frozenset({"destructive", "network_egress"})  # the chat's refusals stay
    assert got.ask_effects == frozenset({"write_workspace", "execute_code"})  # and its asks
    assert got.agent_id == SHIPPED
    plain = agent.policy(ToolPolicy())                                         # a plain chat: as before
    assert plain.ask_effects == frozenset({"write_workspace"}) and plain.never_effects == frozenset({"destructive"})


@pytest.mark.parametrize("inside", [True, False])
def test_a_goal_lead_summoned_works_unasked_only_in_its_persons_workstation(db, monkeypatch, inside):
    from src.agents.summon import summon
    goal = _goal(db)
    monkeypatch.setattr("src.workstation_access.routes_tools", lambda owner: inside)
    got = summon(ADA, goal.lead_agent, mode="agent", db=db)
    asked = set(got.ask_effects) & set(GL.WORK_EFFECTS)
    assert (asked == set()) if inside else asked >= {"execute_code", "write_workspace"}


# ── the picker ────────────────────────────────────────────────────────────

def test_the_picker_lists_saved_agents_and_open_goals_leads_and_never_a_draft(db, data):
    from src.agents.catalogue import own_root, platform_root
    _agent_file(platform_root(), "cart-fixer", "Cart Fixer")                       # an admin approved it
    _agent_file(os.path.join(data, "agent_platform", "proposals", "p1"), "draft-fixer", "Draft Fixer")
    _agent_file(own_root(ADA), "adas-helper", "Ada's Helper")                      # Ada's own
    open_goal = _goal(db)
    done = _goal(db, title="Already shipped")
    T.set_state(done, "done", outcome="Shipped.")
    db.commit()
    team = CC.roster(db, ADA)
    saved = {a["id"] for a in team["saved"]}
    assert {"cart-fixer", "adas-helper", SHIPPED} <= saved
    assert "draft-fixer" not in saved and not any(GL.is_goal_lead(i) for i in saved)
    assert [lead["goal"] for lead in team["leads"]] == [open_goal.id]
    assert team["leads"][0]["id"] == open_goal.lead_agent and team["leads"][0]["kind"] == "lead"


def test_another_persons_goals_and_leads_never_appear(db, data):
    from src.agents.catalogue import own_root
    _agent_file(own_root(BEA), "beas-helper", "Bea's Helper")
    _goal(db, owner=BEA, title="Bea's goal")
    team = CC.roster(db, ADA)
    assert team["leads"] == [] and "beas-helper" not in {a["id"] for a in team["saved"]}
    with pytest.raises(CC.ChildRefused):
        CC.bind_goal(db, ADA, _goal(db, owner=BEA).id, PROJECT)


# ── subtask takes a saved agent ───────────────────────────────────────────

def test_subtask_hands_work_to_a_saved_agent_on_the_fleet_cut_to_the_chat(db):
    child, run, why = CC.hand_off(db, ADA, CHAT, agent=SHIPPED, description="design the cart API",
                                  prompt="Write the cart's endpoints.", workspace=PROJECT,
                                  disabled={"bash"})
    db.commit()
    assert child.lead_agent == SHIPPED and child.title.startswith("API Designer: ")
    kids = CC.children(db, ADA, CHAT)
    assert kids[0]["agent"] == SHIPPED and kids[0]["agent_name"] == "API Designer"
    from src.agents.catalogue import get_agent
    m = get_agent(ADA, SHIPPED)
    tools, _n, _a, _al = F.narrow(m.tools, [], [], [], F.ceiling_for(db, child.id))
    assert set(tools) <= set(CC.chat_kit({"bash"}))                    # never more than the chat
    assert "API Designer on" in CC._report_words(kids[0])


def test_subtask_refuses_a_goals_lead_an_unknown_agent_and_a_saved_reviewer(db):
    goal = _goal(db)
    for agent in (goal.lead_agent, "no-such-agent", "project:helper"):
        with pytest.raises(CC.ChildRefused):
            CC.hand_off(db, ADA, CHAT, agent=agent, description="x", prompt="y", workspace=PROJECT)
    with pytest.raises(CC.ChildRefused):
        CC.hand_off(db, ADA, CHAT, agent=SHIPPED, description="x", prompt="y", workspace=PROJECT,
                    kinds=(CC.REVIEW,))


# ── a goal bound to a project ─────────────────────────────────────────────

def test_a_bound_goals_lead_and_teammates_work_in_its_project(db):
    goal = _goal(db)
    got = CC.bind_goal(db, ADA, goal.id, PROJECT)
    db.commit()
    assert got == {"goal": goal.id, "title": goal.title, "project": PROJECT}
    run, why = runs.prepare(db, ADA, goal)
    db.commit()
    assert CC.workspace_for_hire(db, goal.hire_id) == PROJECT
    mate = F.hand_off(db, ADA, goal, from_agent=goal.lead_agent, to_agent=None, brief="Profile it.",
                      lead={"name": "Profiler", "role": "Profiles.", "tools": ["read_file"]})
    runs.prepare(db, ADA, mate)
    db.commit()
    assert CC.workspace_for_hire(db, mate.hire_id) == PROJECT
    assert [g["goal"] for g in CC.bound_goals(db, ADA, PROJECT)] == [goal.id]
    with pytest.raises(CC.ChildRefused):
        CC.bind_goal(db, ADA, mate.id, PROJECT)             # a teammate follows its goal
    assert CC.unbind_goal(db, ADA, goal.id) is True
    db.commit()
    assert CC.workspace_for_hire(db, goal.hire_id) is None
    assert CC.bound_goals(db, BEA) == []


# ── checkpoints name the agent ────────────────────────────────────────────

class _LocalStation:
    """The workstation's `exec`, run here in a temp folder: real git."""

    async def exec(self, account, command, *, cwd, timeout_s, stdin=None, env=None):
        got = subprocess.run(["bash", "-c", command], cwd=cwd, input=stdin, capture_output=True, text=True,
                             env={**os.environ, **(env or {})}, timeout=60)
        return {"stdout": got.stdout, "stderr": got.stderr, "exit_code": got.returncode}


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_a_leads_write_is_a_checkpoint_that_names_it_and_can_be_undone(tmp_path):
    home, project = tmp_path / "home", tmp_path / "shop"
    home.mkdir(), project.mkdir()
    (project / "cart.py").write_text("def total(items):\n    return sum(items)\n")
    station, lead = _LocalStation(), "goal-abc123"

    async def go():
        before = await C.checkpoint(station, "ada", str(home), str(project), when="before",
                                    session="run-1", tool="edit_file", agent=lead)
        (project / "cart.py").write_text("def total(items):\n    return sum(i.price for i in items)\n")
        after = await C.checkpoint(station, "ada", str(home), str(project), when="after",
                                   session="run-1", tool="edit_file", agent=lead)
        rows = await C.list_checkpoints(station, "ada", str(home), str(project))
        recent = await C.recent_writes(station, "ada", str(home), str(project), seconds=60)
        changed = await C.diff(station, "ada", str(home), str(project), before["id"])
        await C.restore(station, "ada", str(home), str(project), before["id"], session="run-1")
        return before, after, rows, recent, changed
    before, after, rows, recent, changed = asyncio.run(go())
    assert after["agent"] == lead and rows[0]["agent"] == lead
    assert recent[0]["agent"] == lead and recent[0]["files"] == ["cart.py"]
    assert changed["files"][0]["path"] == "cart.py" and changed["files"][0]["by"] == [{"agent": lead, "session": "run-1"}]
    assert (project / "cart.py").read_text() == "def total(items):\n    return sum(items)\n"   # undone


def test_a_checkpoint_with_no_agent_is_the_chats_own():
    rows = C._parse_log(f"{'a' * 40}{C._FIELD}{C._FIELD}1{C._FIELD}after: bash\n\nPantheon-When: after\n{C._SEP}")
    assert rows[0]["agent"] == "" and CC.name_of(ADA, rows[0]["agent"]) == "Code chat"


# ── who's working where ───────────────────────────────────────────────────

def test_the_strip_lists_each_agent_at_work_and_badges_only_fresh_writes(db):
    goal = _goal(db)
    CC.bind_goal(db, ADA, goal.id, PROJECT)
    CC.hand_off(db, ADA, CHAT, agent="explore", description="find the slow query",
                prompt="Where is the cart slow?", workspace=PROJECT)
    db.commit()
    now = 1_000_000.0
    writes = [{"agent": goal.lead_agent, "session": "run-1", "tool": "edit_file", "at": now - 5, "files": ["cart.py"]},
              {"agent": "", "session": CHAT, "tool": "write_file", "at": now - 300, "files": ["old.py", "b.py"]}]
    acp = [{"agent": "claude-code", "name": "Claude Code", "status": "working", "asks": []},
           {"agent": "gemini", "name": "Gemini CLI", "status": "ended", "asks": []}]
    got = CP.strip(db, ADA, PROJECT, writes=writes, acp=acp, now=now)
    kinds = [(w["kind"], w["name"]) for w in got["working"]]
    lead_name = CC.name_of(ADA, goal.lead_agent)
    assert lead_name.startswith("Apollo's lead")
    assert ("writer", lead_name) in kinds and ("writer", "Code chat") in kinds
    assert ("subtask", "Explore") in kinds and ("lead", lead_name) in kinds and ("outside", "Claude Code") in kinds
    assert ("outside", "Gemini CLI") not in kinds
    assert got["writing"] == {"cart.py": lead_name}                   # only the fresh write
    assert CP.strip(db, BEA, PROJECT, writes=[], acp=[], now=now)["working"] == []


def test_the_review_pane_names_who_wrote_each_file():
    files = [{"path": "cart.py", "by": [{"agent": "", "session": CHAT}, {"agent": "explore", "session": "x"}]},
             {"path": "b.py", "by": []}]
    assert [f["by"] for f in CP.named_authors(ADA, files)] == [["Code chat", "Explore"], []]
    rows = CP.named_rows(ADA, [{"id": "1", "agent": "general"}, {"id": "2", "agent": ""}])
    assert [r["agent_name"] for r in rows] == ["General", "Code chat"]


# ── the routes ────────────────────────────────────────────────────────────

def _client(monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.code_routes as code_routes
    from src import code_agents as A
    who = {"user": ADA}
    monkeypatch.setattr(code_routes, "require_user", lambda request: who["user"])

    async def place(request, project, read=False):
        if project != PROJECT:
            from fastapi import HTTPException
            raise HTTPException(400, "Open a project first.")
        return SimpleNamespace(client=None, account=who["user"], root=PROJECT, shared=None, role="owner")

    async def call(p, fn, *args, **kwargs):
        if fn is C.recent_writes:
            return [{"agent": "explore", "session": "s", "tool": "edit_file", "at": 10 ** 12, "files": ["cart.py"]}]
        if fn is C.list_checkpoints:
            return [{"id": "a" * 40, "agent": "general", "when": "after"}]
        return {"files": [{"path": "cart.py", "by": [{"agent": "general", "session": "s"}]}]}

    async def no_agents(*a, **k):
        return []
    monkeypatch.setattr(code_routes, "_place", place)
    monkeypatch.setattr(code_routes, "_checkpoint_call", call)
    monkeypatch.setattr("src.agent_tools.workstation_tools._home_path", lambda *a: _home())
    monkeypatch.setattr(A, "read_agents", no_agents)
    app = FastAPI()
    app.include_router(code_routes.setup_code_routes())
    return TestClient(app), who


async def _home():
    return "/home/ada"


def test_the_routes_list_the_team_the_strip_and_bind_only_the_callers_goals(db, monkeypatch):
    goal = _goal(db)
    c, who = _client(monkeypatch)
    got = c.get("/api/code/agents", params={"project": PROJECT}).json()
    assert SHIPPED in {a["id"] for a in got["saved"]} and got["leads"][0]["goal"] == goal.id
    assert c.get("/api/code/goals", params={"project": PROJECT}).json()["open"][0]["goal"] == goal.id
    bound = c.post("/api/code/goals/bind", json={"goal": goal.id, "project": PROJECT})
    assert bound.status_code == 200, bound.text
    strip = c.get("/api/code/presence", params={"project": PROJECT}).json()
    assert {"Explore"} <= {w["name"] for w in strip["working"]} and strip["writing"] == {"cart.py": "Explore"}
    assert any(w["kind"] == "lead" for w in strip["working"])
    assert c.get("/api/code/checkpoints", params={"project": PROJECT}).json()["checkpoints"][0]["agent_name"] == "General"
    assert c.post("/api/code/checkpoints/diff", json={"project": PROJECT, "base": "a" * 40}).json()["files"][0]["by"] == ["General"]
    who["user"] = BEA
    assert c.post("/api/code/goals/bind", json={"goal": goal.id, "project": PROJECT}).status_code == 404
    assert c.post("/api/code/goals/unbind", json={"goal": goal.id}).status_code == 404
    assert c.get("/api/code/goals", params={"project": PROJECT}).json() == {"project": PROJECT, "bound": [], "open": []}


def test_binding_a_goal_is_the_persons_and_never_the_agents():
    from src.tools import system
    assert '("POST",   "/api/code")' in open(system.__file__).read()


# ── the window ────────────────────────────────────────────────────────────

def test_the_picker_the_strip_and_the_reload_line_name_the_agent():
    script = r"""
import { teamOptions, changedBy, checkpointLabel } from './static/js/codeChatModel.js';
import { childLine } from './static/js/codeChildren.js';
const presence = await import('./static/js/codePresence.js').catch((e) => ({ error: String(e) }));
const team = teamOptions([{id: 'cart-fixer', name: 'Cart Fixer', tagline: 'Fixes carts'}, {id: '', name: 'x'}],
                         [{id: 'goal-1', name: 'Checkout lead', goal: 'g1', goal_title: 'Make checkout faster'}]);
const got = {working: [
  {kind: 'writer', name: 'Code chat', doing: 'changed a.py', active: false},
  {kind: 'lead', name: 'Apollo’s lead', doing: 'profiling', state: 'Working', active: true},
], writing: {'cart.py': 'Apollo’s lead'}};
console.log(JSON.stringify({
  groups: team.map((g) => [g.label, g.options.map((o) => [o.value, o.label])]),
  empty: teamOptions([], []),
  line: changedBy('Apollo’s lead', 'cart.py'),
  plain: changedBy('', 'cart.py'),
  label: checkpointLabel({when: 'before', tool: 'edit_file', agent: 'goal-1', agent_name: 'Apollo’s lead', at: 0}, {}),
  chatLabel: checkpointLabel({when: 'before', tool: 'edit_file', agent: '', agent_name: 'Code chat', at: 0}, {}),
  kid: childLine({agent: 'cart-fixer', agent_name: 'Cart Fixer', description: 'fix totals', state: 'working', state_words: 'Working'}),
  items: presence.stripItems ? presence.stripItems(got).map((i) => i.name) : presence.error,
  writer: presence.writerOf ? [presence.writerOf(got, 'cart.py'), presence.writerOf(got, 'b.py')] : null,
}));
"""
    out = subprocess.run(["node", "--input-type=module", "-e", script], capture_output=True, text=True, cwd=".")
    assert out.returncode == 0, out.stderr
    got = json.loads(out.stdout)
    assert got["groups"] == [["Your saved agents", [["cart-fixer", "Cart Fixer"]]],
                             ["Apollo’s goal leads", [["goal-1", "Checkout lead (Make checkout faster)"]]]]
    assert got["empty"] == []
    assert got["line"] == "Apollo’s lead changed cart.py" and got["plain"] == "cart.py changed in your workstation"
    assert got["label"] == "Before edit_file by Apollo’s lead ()" and got["chatLabel"] == "Before edit_file ()"
    assert got["kid"] == "Cart Fixer · fix totals — Working"
    assert got["items"] == ["Apollo’s lead"]                   # the stale writer gives way to work going on
    assert got["writer"] == ["Apollo’s lead", ""]


def test_the_window_wires_the_strip_the_badges_and_project():
    src = open("static/js/codeWindow.js").read()
    assert "createPresence(" in src and "_presence.writer(path)" in src and "cde-tab-agent" in src
    assert "window.pantheonCode = Object.freeze({ open, reveal, highlight, clear: clearMarks, state, project," in src
    assert "/api/code/goals/bind" in src
    chat = open("static/js/codeChat.js").read()
    assert "M.teamOptions(got && got.saved, got && got.leads)" in chat
