# SPDX-License-Identifier: AGPL-3.0-or-later
"""A task's result goes out through an MCP server only when its owner is an admin.

The MCP servers are the operator's, signed in with the operator's own accounts,
and the table in `THREAT_MODEL.md` gives MCP tools to admins alone. A chat, an
MCP step in a workflow and `app_api` all hold that line. A task's *Output* names
an MCP tool too (`output_target = "mcp__<server>__<tool>"`), and it is held to
the same rule at each door: the picker, create, edit, resume, run, a workflow
step's save, the agent's `manage_tasks`, and the run itself for a task stored
before the rule. An admin's task delivers as it always did.
"""
from __future__ import annotations

import textwrap

import pytest

from tests.helpers.gated_app import gated_app_probe

PROBE = textwrap.dedent('''
    import asyncio
    from types import SimpleNamespace
    from core.database import ScheduledTask, SessionLocal, TaskRun
    from src import tool_utils
    from src.event_bus import get_task_scheduler
    from src.tools.system import do_manage_tasks

    TOOL = "mcp__mail__send_message"
    CALLS = []

    class Manager:
        def get_all_tools(self):
            return [{"name": "send_message", "qualified_name": TOOL, "server_name": "Mail",
                     "description": "", "input_schema": {}}]
        async def call_tool(self, name, args):
            CALLS.append([name, args.get("body")])
            return {"stdout": "sent", "exit_code": 0}

    manager = Manager()
    tool_utils.get_mcp_manager = lambda: manager
    from src import builtin_actions
    async def made(owner, **kw):
        return "made by " + str(owner), True
    builtin_actions.BUILTIN_ACTIONS["tidy_sessions"] = made

    scheduler = app_module.task_scheduler

    def body(**kw):
        return {"name": "Send it", "task_type": "action", "action": "tidy_sessions",
                "trigger_type": "manual", **kw}

    def stored(owner):
        db = SessionLocal()
        try:
            row = ScheduledTask(id="old-" + owner, owner=owner, name="Older task", task_type="action",
                                action="tidy_sessions", trigger_type="manual", status="active",
                                output_target=TOOL)
            db.add(row); db.commit()
            return row.id
        finally:
            db.close()

    def run(task_id):
        async def go():
            run_id = "run-" + task_id
            assert await scheduler.run_task_now(task_id, run_id=run_id)
            for _ in range(200):
                db = SessionLocal()
                try:
                    r = db.query(TaskRun).filter(TaskRun.id == run_id).first()
                    if r is not None and r.finished_at is not None:
                        return [r.status, r.result or r.error or ""]
                finally:
                    db.close()
                await asyncio.sleep(0.05)
            return ["unfinished", ""]
        return asyncio.run(go())

    for who in (MEMBER, ADMIN):
        c = client(who)
        out = RESULT[who] = {}
        out["offered"] = [t["value"] for t in c.get("/api/tasks/meta/output-targets").json()["targets"]]
        out["create"] = c.post("/api/tasks", json=body(output_target=TOOL)).status_code
        plain = c.post("/api/tasks", json=body(output_target="session")).json()["id"]
        out["edit"] = c.put("/api/tasks/" + plain, json={"output_target": TOOL}).status_code
        old = stored(who)
        out["dry"] = c.post("/api/tasks/" + old + "/run?dry=true").status_code
        out["run_door"] = c.post("/api/tasks/" + old + "/run").status_code if who == MEMBER else 200
        del CALLS[:]
        out["run"] = run(old)
        out["calls"] = list(CALLS)
        out["resume"] = c.post("/api/tasks/" + old + "/resume").status_code
        wf = c.post("/api/workflows", json={"name": "Steps"}).json()["workflow"]
        step = {"id": "a", "kind": "action", "label": "Send", "position": None,
                "config": {"action": "tidy_sessions", "output_target": TOOL}}
        got = c.get("/api/workflows/" + wf["id"]).json()["workflow"]
        saved = c.put("/api/workflows/" + wf["id"], json={
            "base_version": got["version"], "name": "Steps",
            "graph": {**got["graph"], "nodes": [step], "edges": [{"from": "start", "port": "success", "to": "a"}]}})
        out["workflow_save"] = [saved.status_code, saved.text]
        tool = asyncio.run(do_manage_tasks(json.dumps({
            "action": "create", "name": "t", "task_type": "action", "action_name": "tidy_sessions",
            "trigger_type": "manual", "output_target": TOOL}), owner=who))
        out["tool"] = tool.get("error") or "created"
''')


@pytest.fixture(scope="module")
def answers(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("mcp_delivery"), PROBE)


TOOL = "mcp__mail__send_message"


def test_an_admins_task_delivers_through_the_server(answers):
    mine = answers["ada"]
    assert TOOL in mine["offered"]
    assert (mine["create"], mine["edit"], mine["dry"], mine["resume"]) == (200, 200, 200, 200)
    assert mine["run"][0] == "success"
    assert mine["calls"] == [[TOOL, "made by ada"]]
    assert mine["workflow_save"][0] == 200, mine["workflow_save"]
    assert mine["tool"] == "created"


def test_a_members_task_never_reaches_the_server(answers):
    theirs = answers["bob"]
    assert theirs["calls"] == []
    assert theirs["run"][0] == "skipped" and "requires admin privileges" in theirs["run"][1]


def test_every_door_a_member_has_says_so_first(answers):
    theirs = answers["bob"]
    assert theirs["offered"] == ["session", "notification", "email"]
    assert (theirs["create"], theirs["edit"], theirs["dry"], theirs["run_door"], theirs["resume"]) \
        == (403, 403, 403, 403, 403)
    assert theirs["workflow_save"][0] == 403 and "requires admin privileges" in theirs["workflow_save"][1]
    assert "requires admin privileges" in theirs["tool"]
