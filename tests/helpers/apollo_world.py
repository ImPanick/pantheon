# SPDX-License-Identifier: AGPL-3.0-or-later
"""The world Apollo's goal suite runs in (`tests/test_apollos_goal_suite_*`).

Everything that decides is real (`Law 20`): the real `TaskScheduler` from
`run_task_now` down, the real agent loop, the real approval gate and store,
the real `fleet` and `update_plan` tools, Apollo's own tables in a real SQLite
file. What is not real is what would reach outside:

  * **the model.** Each agent on a goal is cast by name (`cast`): a list of
    runs, each a list of what it says in turn. A reply calls a tool the way a
    model with no tool calling does, in a fence (```` ```bash ````), so the
    suite reads as a transcript. An agent with nothing left to say reports.
  * **the workstation.** A shell command, a file write or a click is recorded
    (`ran`) and answered from `outputs` (the first key the command contains),
    or fails with what `fails` says for it.

`computer_use` is the person's switch (`approval_mode.workstation_lift_for`);
`workstation_on` is whether their tools route to their own workstation.

The same goals run against a real model with `scripts/apollo_goal_suite.py`.
"""
from __future__ import annotations

import asyncio
import json
import re
from typing import Any, Dict, List

import pytest

from src.task_scheduler import TaskScheduler
from src.tool_approvals import tool_approval_store
from tests.helpers.walker_harness import make_db

OWNER = "alice"
APOLLO_URL = "http://127.0.0.1:9/v1"      # the endpoint `make_db` registers
APOLLO_MODEL = "scripted"
WHO = {"x-test-user": OWNER}

#: The tools whose real implementation runs: they are Apollo's own and reach
#: nothing outside the database.
REAL_TOOLS = frozenset({"update_plan", "fleet"})
HAND_TOOLS = frozenset({"bash", "python", "write_file", "edit_file", "read_file", "ls", "grep",
                        "glob", "computer"})

DOWN = "\x00endpoint down: "
HOLD = "\x00hold: "

_LEADING = re.compile(r"You are (.+?), leading a goal")
_SPAWNED = ("_execute_task", "_start_apollo_after", "_settle_apollo", "_note_apollo_run")


def plan(*steps, done=0):
    """An `update_plan` call with these steps, the first `done` ticked."""
    body = "\n".join(f"- [{'x' if i < done else ' '}] {s}" for i, s in enumerate(steps))
    return "```update_plan\n" + json.dumps({"plan": body}) + "\n```"


def fleet(action, **args):
    return "```fleet\n" + json.dumps({"action": action, **args}) + "\n```"


def bash(command):
    return f"```bash\n{command}\n```"


def down(why="Connection refused"):
    """The endpoint failed instead of answering (what `llm_core` yields for it)."""
    return DOWN + why


def hold(said):
    """The model takes its time over this turn: nothing comes back until the
    test calls `w.release()`. What a slow local model's turn is to a person
    who presses something meanwhile."""
    return HOLD + said


def report(*lines):
    return "## Report\n" + "\n".join(f"- {line}" for line in lines) + "\n\n## Carry forward\nnothing"


class GoalWorld:
    def __init__(self):
        self.cast: Dict[str, List[List[str]]] = {}
        self.turns: Dict[str, List[int]] = {}        # name -> [run index, turn in the run]
        self.heard: List[Dict[str, Any]] = []        # every model call: who, the messages
        self.ran: List[tuple] = []                   # (tool, content) the workstation was sent
        self.outputs: Dict[str, str] = {}
        self.fails: Dict[str, str] = {}              # as `outputs`, for a call that fails: what it says
        self.posted: List[tuple] = []                # Apollo's lines: (owner, line, meta)
        self.computer_use = True
        self.workstation_on = True
        self.holding = 0                             # model turns held open right now
        self._gate = None

    # ── the model ───────────────────────────────────────────────────────────
    def says(self, name: str, *runs: List[str]) -> None:
        """Cast `name` (as its lead is named on the goal): one list per run."""
        self.cast[name] = [list(r) for r in runs]

    def _reply(self, messages, tools) -> str:
        system = "\n".join(str(m.get("content") or "") for m in messages if m.get("role") == "system")
        found = _LEADING.search(system)
        who = found.group(1) if found else ""
        first = not any(m.get("role") == "assistant" for m in messages)
        at = self.turns.setdefault(who, [-1, 0])
        if first:
            at[0] += 1
            at[1] = 0
        runs = self.cast.get(who) or []
        said = (runs[at[0]][at[1]] if at[0] < len(runs) and at[1] < len(runs[at[0]])
                else report("Nothing more to do."))
        self.heard.append({"who": who, "run": at[0], "turn": at[1],
                           "tools": [tool["function"]["name"] for tool in tools or []],
                           "messages": [dict(m) for m in messages], "said": said})
        at[1] += 1
        return said

    def release(self) -> None:
        """Let every held turn (`hold`) answer."""
        if self._gate is not None:
            self._gate.set()

    async def until(self, what, *, rounds=1500):
        """Wait until `what()` is true: for a moment in the middle of a run,
        where `quiet` would wait for the run to end."""
        for _ in range(rounds):
            if what():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("it never came true")

    def told(self, name: str, run: int = 0) -> str:
        """Everything `name` was sent on its first call of run `run`."""
        for h in self.heard:
            if h["who"] == name and h["run"] == run and h["turn"] == 0:
                return "\n".join(str(m.get("content") or "") for m in h["messages"])
        raise AssertionError(f"{name} never ran (run {run}); ran: "
                             f"{sorted({(h['who'], h['run']) for h in self.heard})}")

    def commands(self) -> List[str]:
        return [content for tool, content in self.ran if tool == "bash"]

    # ── the person, through the real routes ─────────────────────────────────
    def client(self):
        """An HTTP client on the test's own loop (httpx's ASGI transport), so
        a run a route starts goes on after the response."""
        import httpx
        return httpx.AsyncClient(transport=httpx.ASGITransport(app=self.app), base_url="http://test")

    async def get(self, path):
        async with self.client() as c:
            r = await c.get(path)
            assert r.status_code == 200, (path, r.status_code, r.text)
            return r.json()

    async def post(self, path, body=None, *, expect=200):
        async with self.client() as c:
            r = await c.post(path, json=body or {})
            assert r.status_code == expect, (path, r.status_code, r.text)
            return r.json()

    async def patch(self, path, body):
        async with self.client() as c:
            r = await c.patch(path, json=body)
            assert r.status_code == 200, (path, r.status_code, r.text)
            return r.json()

    async def go(self, title, **more):
        """What *Start it* does: `POST /api/apollo/tasks` with `start`, then
        wait for everything that set going. Answers the goal's id."""
        out = await self.post("/api/apollo/tasks", {"title": title, "start": True, **more})
        await self.quiet()
        return out["id"]

    async def task(self, task_id):
        """The goal as the board's route shows it."""
        return await self.get(f"/api/apollo/tasks/{task_id}")

    async def team(self, task_id):
        return await self.get(f"/api/apollo/tasks/{task_id}/team")

    async def cards(self):
        return (await self.get("/api/apollo/approvals"))["approvals"]

    async def answer_card(self, card, decision="approve_task"):
        out = await self.post(f"/api/tasks/{card['run_task_id']}/runs/{card['run_id']}/answer",
                              {"approval_id": card["approval_id"], "decision": decision})
        await self.quiet()
        return out

    async def quiet(self, *, rounds=1500):
        """Until nothing Apollo spawned is still going: a run, the fleet's
        next run waiting for its turn, a goal being asked what is true."""
        for _ in range(rounds):
            await asyncio.sleep(0.01)
            if self.s._executing:
                continue
            pending = [t for t in asyncio.all_tasks()
                       if t is not asyncio.current_task() and not t.done()
                       and any(name in repr(t.get_coro()) for name in _SPAWNED)]
            if not pending:
                return
        raise AssertionError(f"Apollo's runs did not settle: {self.s._executing}")


async def primary_request(candidates, kwargs):
    """Build the request before the scripted provider reads, waits or answers.

    The loop supplies the unshaped conversation and a per-candidate factory.
    Only the latter checks capacity and tells the run watch what was sent.
    """
    return await kwargs["candidate_request_factory"](0, *candidates[0])


@pytest.fixture
def goal_world(monkeypatch, tmp_path):
    import src.agent_loop as agent_loop
    import src.tool_execution as tool_execution
    import src.task_endpoint as task_endpoint
    from src import event_bus
    from src.agent_tools import workstation_tools
    from src.apollo import goal_lead, lead
    import src.workstation_access as workstation_access
    import routes.apollo_routes as apollo_routes

    w = GoalWorld()
    w.factory = make_db(monkeypatch, tmp_path / "apollo.db")
    tool_approval_store._pending.clear()

    async def model(candidates, messages, **kwargs):
        request = await primary_request(candidates, kwargs)
        said = w._reply(request["messages"], request["kwargs"]["tools"])
        if said.startswith(HOLD):
            if w._gate is None:
                w._gate = asyncio.Event()
            w.holding += 1
            try:
                await w._gate.wait()
            finally:
                w.holding -= 1
            said = said[len(HOLD):]
        if said.startswith(DOWN):
            yield f"data: {json.dumps({'error': said[len(DOWN):]})}\n\n"
        else:
            yield f"data: {json.dumps({'delta': said})}\n\n"
        yield "data: [DONE]\n\n"

    real = tool_execution._execute_tool_block_impl

    async def far_end(block, **kwargs):
        if block.tool_type in REAL_TOOLS:
            return await real(block, **kwargs)
        w.ran.append((block.tool_type, block.content))
        wrong = next((out for key, out in w.fails.items() if key in str(block.content)), None)
        if wrong is not None:
            return f"{block.tool_type}: failed", {"output": wrong, "exit_code": 1}
        said = next((out for key, out in w.outputs.items() if key in str(block.content)), "ok")
        return f"{block.tool_type}: ran", {"output": said, "exit_code": 0}

    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", model)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None, raising=False)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: set(), raising=False)
    monkeypatch.setattr(agent_loop, "workstation_lift_for", lambda owner, **k: bool(w.computer_use))
    monkeypatch.setattr(tool_execution, "_execute_tool_block_impl", far_end)
    monkeypatch.setattr(task_endpoint, "resolve_task_candidates", lambda **kw: [])
    monkeypatch.setattr(workstation_tools, "routes",
                        lambda tool, owner=None: bool(w.workstation_on) and tool in HAND_TOOLS)
    monkeypatch.setattr(workstation_access, "routes_tools", lambda owner: bool(w.workstation_on))
    monkeypatch.setattr(goal_lead, "BASE_DIR", str(tmp_path / "leads"))
    monkeypatch.setattr(lead, "pick_lead", lambda owner, text: None)
    monkeypatch.setattr(apollo_routes, "SessionLocal", w.factory)

    w.s = TaskScheduler(None)
    w.s._log_to_assistant = lambda *a, **k: None
    w.s._post_to_apollo = lambda owner, line, meta: w.posted.append((owner, line, meta))
    w.s.APOLLO_SETTLE_SECONDS = 0.05
    from src.apollo import runs as apollo_runs
    monkeypatch.setattr(apollo_runs, "SETTLE_AGAIN_SECONDS", 0.05)   # a run put off for room
    monkeypatch.setattr(apollo_runs, "START_OWED_AGAIN", 0.05)       # a next run on its way
    monkeypatch.setattr(event_bus, "_task_scheduler", w.s)

    # The person's app: Apollo's routes, and the tasks' (a card is answered there).
    from fastapi import FastAPI
    import routes.task.task_routes as task_routes
    from tests.helpers.signed_in import as_person
    monkeypatch.setattr(task_routes, "SessionLocal", w.factory)
    w.app = as_person(FastAPI(), OWNER)
    w.app.include_router(apollo_routes.setup_apollo_routes())
    w.app.include_router(task_routes.setup_task_routes(w.s))

    # Apollo's own chat, on the model the person picked for it.
    from core.database import CrewMember, Session as DbSession, utcnow_naive
    db = w.factory()
    now = utcnow_naive()
    db.add(DbSession(id="apollo-chat", name="Apollo", endpoint_url=APOLLO_URL, model=APOLLO_MODEL,
                     owner=OWNER, mode="agent", folder="Apollo", created_at=now, updated_at=now))
    db.add(CrewMember(id="apollo", owner=OWNER, name="Apollo", is_default_assistant=True,
                      session_id="apollo-chat"))
    db.commit()
    db.close()
    return w
