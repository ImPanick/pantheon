# SPDX-License-Identifier: AGPL-3.0-or-later
"""When an account is closed or renamed, what was running for it stops and what
Pantheon held in memory under its name goes, so the name's next holder starts
with nothing (`src/account_work.py`)."""
import asyncio
import importlib
import json
import time
from types import SimpleNamespace

import pytest

from src import account_work, agent_runs, background_tasks
from src.agent_tools import ToolBlock
from src.owner_ids import RunsFor
from tests.helpers.signed_in import signed_in
from tests.test_deleted_account_data_is_never_inherited import _client, _seed, am, db  # noqa: F401

NAMES = ("bash", "amara")   # a person may have a name some registry uses for its own keys


@pytest.fixture
def people(monkeypatch, tmp_path):
    return signed_in(monkeypatch, tmp_path / "people", members=("amara", "bo"))


@pytest.mark.parametrize("module, name", account_work._UNDER_A_NAME)
def test_every_store_listed_is_there_and_drops_only_the_named_person(module, name, monkeypatch):
    from src.workstation_access import account_of
    found = importlib.import_module(module)
    assert isinstance(getattr(found, name), dict)
    held = {"bo": 1, ("bo", "x"): 1, (account_of("bo"), "/p"): 1}
    gone = {k: SimpleNamespace(gone=False) for k in
            ("amara", ("amara", "x"), account_of("amara"), (account_of("amara"), "/p", "py"),
             (7, account_of("amara"), "/p"))}
    monkeypatch.setattr(found, name, {**held, **gone})
    account_work.forget(SimpleNamespace(), ["Amara"])
    assert getattr(found, name) == held


def test_registries_that_are_not_about_people_keep_their_keys():
    from src.tool_capabilities import _REGISTRY
    before = set(_REGISTRY)
    assert "bash" in before
    account_work.forget(SimpleNamespace(), NAMES)
    assert set(_REGISTRY) == before


def test_a_run_knows_when_its_account_was_closed_renamed_or_replaced(people):
    renamed, closed, stays = RunsFor("amara"), RunsFor("bo"), RunsFor("ada")
    nobody = RunsFor(None)
    assert [r.ended() for r in (renamed, closed, stays, nobody)] == [None] * 4

    assert people.rename_user("amara", "amy", "ada")
    assert "name changed" in renamed.ended()
    assert people.delete_user("bo", "ada")
    assert "closed" in closed.ended()
    assert people.create_user("bo", "correct-horse-battery")
    assert "closed" in closed.ended()   # the same name, another person
    assert stays.ended() is None and nobody.ended() is None


def test_a_tool_does_nothing_for_an_account_that_ended(people, monkeypatch):
    from src import tool_execution
    from src.tool_capabilities import ToolRunSecurityContext
    ran = []

    async def _dispatch(*a, **k):
        ran.append(a)
        return "ran", {"output": "ran", "exit_code": 0}
    monkeypatch.setattr(tool_execution, "_execute_tool_block_impl", _dispatch)
    context = ToolRunSecurityContext(runs_for=RunsFor("bo"))
    assert people.delete_user("bo", "ada") and people.create_user("bo", "correct-horse-battery")
    _desc, result = asyncio.run(tool_execution.execute_tool_block(
        ToolBlock("manage_notes", json.dumps({"action": "add", "title": "late"})),
        owner="bo", security_context=context))
    assert "closed" in result["error"] and not ran


@pytest.mark.parametrize("change, said", [
    (lambda a: a.rename_user("bo", "beau", "ada"), "name changed"),
    (lambda a: a.delete_user("bo", "ada") and a.create_user("bo", "correct-horse-battery"), "closed")])
def test_an_agents_run_ends_at_the_next_step_and_says_why(people, monkeypatch, change, said):
    from src import agent_loop
    asked = []

    async def model(candidates, messages, **kwargs):
        asked.append(1)
        calls = [{"name": "bash", "arguments": json.dumps({"command": f"echo {len(asked)}"})}]
        yield f'data: {json.dumps({"type": "tool_calls", "calls": calls})}\n\n'
        yield "data: [DONE]\n\n"

    async def tool(block, *args, **kwargs):
        assert change(people)
        return block.tool_type, {"output": "ok", "exit_code": 0}
    monkeypatch.setattr(agent_loop, "stream_llm_with_fallback", model)
    monkeypatch.setattr(agent_loop, "execute_tool_block", tool)
    monkeypatch.setattr(agent_loop, "get_mcp_manager", lambda: None)
    monkeypatch.setattr(agent_loop, "blocked_tools_for_owner", lambda owner: set())
    monkeypatch.setattr(agent_loop, "_agent_route_tool_mode", lambda *a, **k: (True, False, False))

    async def go():
        return [c async for c in agent_loop.stream_agent_loop(
            "http://local.test/v1", "small", [{"role": "user", "content": "run it"}], max_rounds=6,
            relevant_tools={"bash"}, owner="bo", _is_teacher_run=True)]
    said_words = "".join(json.loads(c[6:]).get("delta", "") for c in asyncio.run(go()) if c.startswith("data: {"))
    assert len(asked) == 1 and said in said_words


def test_what_runs_for_a_person_is_stopped_and_nobody_elses(db, monkeypatch):  # noqa: F811
    from core.database import ScheduledTask
    from src import event_bus
    _seed(db, "amara")
    _seed(db, "bo")
    s = db.SessionLocal()
    s.add_all([ScheduledTask(id=f"job-{o}", owner=o, name="j", prompt="p", schedule="daily") for o in ("amara", "bo")])
    s.commit()
    s.close()
    told = []

    class _Scheduler:
        async def stop_task(self, task_id):
            told.append(task_id)

        def forget_owner(self, name):
            told.append(name)
    monkeypatch.setattr(event_bus, "_task_scheduler", _Scheduler())
    research = {f"r-{o}": {"owner": o, "status": "running"} for o in ("amara", "bo")}
    state = SimpleNamespace(research_handler=SimpleNamespace(
        _active_tasks=research, cancel_research=lambda sid: research[sid].update(status="cancelled")))

    async def go():
        async def forever():
            await asyncio.sleep(60)
        chats = {o: asyncio.create_task(forever()) for o in ("amara", "bo")}
        for o, task in chats.items():
            run = SimpleNamespace(task=task, status="running", subscribers=[], run_id=o)
            monkeypatch.setitem(agent_runs._RUNS, f"chat-{o}", run)
        after = {o: background_tasks.spawn_tracked(forever(), owner=o) for o in ("amara", "bo")}
        await asyncio.sleep(0)
        await account_work.stop(state, ["amara"])
        account_work.forget(state, ["amara"])
        done = {o: (chats[o].done(), after[o].done()) for o in chats}
        for task in (*chats.values(), *after.values()):
            task.cancel()
        return done
    assert asyncio.run(go()) == {"amara": (True, True), "bo": (False, False)}
    assert told == ["job-amara", "amara"]
    assert (research["r-amara"]["status"], research["r-bo"]["status"]) == ("cancelled", "running")


def test_a_renamed_person_still_collects_what_waited_for_them():
    from src.task_scheduler import TaskScheduler
    scheduler = TaskScheduler.__new__(TaskScheduler)
    scheduler._pending_notifications = [{"owner": "amara", "task_name": "a"}, {"owner": "bo", "task_name": "b"}]
    scheduler.rename_notifications("amara", "amy")
    assert scheduler.pop_notifications(owner="amara") == []
    assert [n["task_name"] for n in scheduler.pop_notifications(owner="amy")] == ["a"]


def test_another_copy_carries_a_rename_on_and_ends_a_closed_accounts_work(monkeypatch):
    from src import bus, event_bus
    heard, said, told = {}, [], []
    monkeypatch.setattr(bus, "on", heard.__setitem__)
    monkeypatch.setattr(bus, "publish", lambda topic, body: said.append((topic, body)))
    monkeypatch.setattr(event_bus, "_task_scheduler", None)
    research = {"r": {"owner": "amara", "status": "running"}}

    def rename_owner(old, new):
        told.append((old, new))
        research["r"]["owner"] = new
    there = SimpleNamespace(research_handler=SimpleNamespace(
        _active_tasks=research, rename_owner=rename_owner,
        cancel_research=lambda sid: research[sid].update(status="cancelled")))
    account_work.listen(there)

    def other_copy_hears():
        topic, body = said.pop()
        asyncio.run(heard[topic](body, "another"))
    account_work.renamed(SimpleNamespace(), "amara", "amy")
    other_copy_hears()
    assert told == [("amara", "amy")] and research["r"] == {"owner": "amy", "status": "running"}
    account_work.forget(SimpleNamespace(), ["amy"])
    other_copy_hears()
    assert research["r"]["status"] == "cancelled"


def test_the_next_person_of_a_name_is_given_the_built_in_tasks(monkeypatch):
    from src.task_scheduler import TaskScheduler
    scheduler = TaskScheduler.__new__(TaskScheduler)
    scheduler._pending_notifications = [{"owner": "amara"}, {"owner": "bo"}]
    monkeypatch.setattr(scheduler, "_owners_in_auth_file", lambda: {"amara", "bo"})
    given = []

    async def give(owner):
        given.append(owner)
    monkeypatch.setattr(scheduler, "ensure_defaults", give)
    asyncio.run(scheduler._seed_defaults_for_new_owners())
    scheduler.forget_owner("amara")
    asyncio.run(scheduler._seed_defaults_for_new_owners())
    assert given == ["amara", "bo", "amara"]
    assert scheduler._pending_notifications == [{"owner": "bo"}]


def test_closing_and_renaming_an_account_both_let_go_of_its_name(db, am, monkeypatch):  # noqa: F811
    import core.auth
    from src import infra, person_networks
    monkeypatch.setattr(core.auth, "_SHARED_AUTH_MANAGER", am)
    for name in ("alice", "cleo"):
        assert am.create_user(name, "password1")
        for cache in (infra._cache, person_networks._cache):
            monkeypatch.setitem(cache, name, (time.monotonic(), ["kept"]))
    root = _client(am, "root")
    assert root.request("DELETE", "/api/auth/users", json={"username": "alice"}).status_code == 200
    r = root.put("/api/auth/users/cleo/rename", json={"username": "chloe"})
    assert r.status_code == 200, r.text
    for cache in (infra._cache, person_networks._cache):
        assert not {"alice", "cleo"} & set(cache)


def test_erased_memories_leave_the_search_index_too(db, monkeypatch):  # noqa: F811
    from src import memory_vector
    from src.account_data import erase_owner
    _seed(db, "alice")
    json.dump([{"id": "file-a", "owner": "alice", "text": "a"}, {"id": "file-b", "owner": "bob", "text": "b"}],
              open(db.tmp / "memory.json", "w"))
    removed = []
    monkeypatch.setattr(memory_vector, "_installed", SimpleNamespace(remove=removed.append))
    erase_owner(SimpleNamespace(), ["alice"])
    assert sorted(removed) == ["file-a", "mem-alice"]
