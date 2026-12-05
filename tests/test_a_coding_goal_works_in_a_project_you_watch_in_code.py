# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal that writes code works in a project the person watches in Code.

The owner's Keystone test (2026-12-05): "IF Apollo get's a coding task, it
must use the IDE... Loading the project in it, creating the base of the
project/file structure etc... So the user can see everything in real-time as
well." In that test the lead wrote `keystone-inc/index.html` into its own run
folder while the Code window said "No project".

Checked here, with the real `code_project.py`, `code_children.bind_goal`,
`tasks.create`, `runs.prepare` and the goal suite's world, over a fake
workstation that lists and makes folders:
  * a goal that writes code is told from one that doesn't;
  * its project is a folder the goal names, when the person has one (the
    Keystone site was a project he had started), or a new one named from the
    goal, made in their projects folder;
  * the goal is bound to it, so its lead and its teammates work there, and
    the board carries it so the Apollo page can open it in Code;
  * a goal the person bound stays where they put it, and nothing is bound for
    a goal that writes no code, a teammate's task, or a person whose tools
    don't run in their workstation;
  * a lead whose goal has a project is told where it works and that the
    person watches each change, and its run works in that folder.
"""
from __future__ import annotations

import asyncio
import posixpath

import pytest

from src import code_children as CC
from src.apollo import code_project as CP
from src.apollo import fleet as F
from src.apollo import runs
from src.apollo import tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.apollo_world import goal_world, plan, report  # noqa: F401  (fixture)

ADA = "ada"
HOME = "/home/ada"
PROJECTS = f"{HOME}/projects"
KEYSTONE = "Design and build the Keystone Inc website"


class _Station:
    """A workstation with a projects folder: lists it, and makes folders."""

    def __init__(self, folders=()):
        self.folders = set(folders)
        self.ran = []

    async def list(self, account, path=None, **kw):
        if path is None:
            return {"path": HOME, "entries": []}
        return {"path": path, "entries": [{"path": f, "type": "dir"} for f in sorted(self.folders)]
                if path == PROJECTS else []}

    async def health(self):
        return {}

    async def exec(self, account, command, **kw):
        self.ran.append(command)
        self.folders.add(posixpath.basename(command.split()[-1].strip("'")))
        return {"stdout": "", "stderr": "", "exit_code": 0}


@pytest.fixture
def station(monkeypatch):
    s = _Station()
    import src.agent_tools.workstation_tools as W
    import src.workstation_access as A

    async def _sync(client):
        return {}

    async def _home(client, account):
        return HOME

    async def _vet(owner, raw):
        return raw if str(raw or "").startswith(PROJECTS + "/") else None
    monkeypatch.setattr(A, "routes_tools", lambda owner: True)
    monkeypatch.setattr(A, "workstation_for", lambda owner, **k: (s, owner))
    monkeypatch.setattr(A, "sync_config", _sync)
    monkeypatch.setattr(W, "_home_path", _home)
    monkeypatch.setattr(W, "vet_workspace", _vet)
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    return s


@pytest.fixture
def db(apollo_db):
    d = apollo_db()
    yield d
    d.close()


def _goal(db, title=KEYSTONE, **kw):
    t = T.create(db, ADA, title=title, started_by="person", **kw)
    db.commit()
    return t


def test_a_goal_that_writes_code_is_told_from_one_that_doesnt():
    assert CP.is_coding(KEYSTONE)
    assert CP.is_coding("Fix the login bug in the shop app")
    assert CP.is_coding("Orchestrate DevOps for the landing page")
    assert not CP.is_coding("Plan the garden for spring")
    assert not CP.is_coding("Apply for the passport renewal")


def test_a_new_project_is_named_from_the_goal_less_the_verbs_of_the_ask():
    assert CP.slug(KEYSTONE) == "keystone-inc-website"
    assert CP.slug("Build it") == "apollo-project"


def test_the_project_the_goal_names_is_the_longest_one_it_names():
    found = [{"name": "keystone", "path": f"{PROJECTS}/keystone"},
             {"name": "keystone-inc", "path": f"{PROJECTS}/keystone-inc"},
             {"name": "shop", "path": f"{PROJECTS}/shop"}]
    assert CP.named_project(found, KEYSTONE) == f"{PROJECTS}/keystone-inc"
    assert CP.named_project(found, "Build a blog") is None


def test_a_coding_goal_works_in_the_project_it_names(db, station):
    station.folders.update({"keystone-inc", "shop"})
    goal = _goal(db)
    got = asyncio.run(CP.ensure(db, ADA, goal))
    assert got == f"{PROJECTS}/keystone-inc" and station.ran == [], "an existing project is used, not made"
    run, _why = runs.prepare(db, ADA, goal)
    db.commit()
    assert CC.workspace_for_hire(db, goal.hire_id) == got
    mate = F.hand_off(db, ADA, goal, from_agent=goal.lead_agent, to_agent=None, brief="Write the CSS.",
                      lead={"name": "Stylist", "role": "Styles.", "tools": ["read_file", "write_file"]})
    runs.prepare(db, ADA, mate)
    db.commit()
    assert CC.workspace_for_hire(db, mate.hire_id) == got, "a teammate works there too"
    shown = T.to_dict(goal)
    assert shown["code_project"] == {"path": got, "name": "keystone-inc"}


def test_with_no_project_named_one_is_made_from_the_goal(db, station):
    goal = _goal(db)
    got = asyncio.run(CP.ensure(db, ADA, goal))
    assert got == f"{PROJECTS}/keystone-inc-website"
    assert station.ran == [f"mkdir -p {PROJECTS}/keystone-inc-website"]
    assert asyncio.run(CP.ensure(db, ADA, goal)) == got and len(station.ran) == 1, "made once"


def test_the_code_page_follows_a_new_project_before_its_first_file(db, station):
    import src.code_focus as FOCUS
    FOCUS._reset_for_tests()
    goal = _goal(db)
    got = asyncio.run(CP.ensure(db, ADA, goal))
    seen = FOCUS.latest(ADA)
    assert seen and seen["project"] == got and seen["agent_name"] == "Apollo", "the page follows Apollo there"
    first = seen["seq"]
    asyncio.run(CP.ensure(db, ADA, goal))
    assert FOCUS.latest(ADA)["seq"] == first, "noted once, when bound"
    FOCUS._reset_for_tests()


def test_a_goal_the_person_bound_stays_where_they_put_it(db, station):
    goal = _goal(db)
    CC.bind_goal(db, ADA, goal.id, f"{PROJECTS}/mine")
    db.commit()
    assert asyncio.run(CP.ensure(db, ADA, goal)) == f"{PROJECTS}/mine" and station.ran == []


def test_nothing_is_bound_where_no_code_is_written_or_no_workstation_runs_it(db, station, monkeypatch):
    garden = _goal(db, title="Plan the garden for spring")
    assert asyncio.run(CP.ensure(db, ADA, garden)) is None
    assert CP.goal_of_hire(db, None) is None
    goal = _goal(db)
    runs.prepare(db, ADA, goal)
    mate = F.hand_off(db, ADA, goal, from_agent=goal.lead_agent, to_agent=None, brief="Write the CSS.",
                      lead={"name": "Stylist", "role": "Styles.", "tools": ["read_file"]})
    runs.prepare(db, ADA, mate)
    db.commit()
    assert CP.goal_of_hire(db, goal.hire_id).id == goal.id
    assert CP.goal_of_hire(db, mate.hire_id) is None, "a teammate's task follows its goal"
    import src.workstation_access as A
    monkeypatch.setattr(A, "routes_tools", lambda owner: False)
    assert asyncio.run(CP.ensure(db, ADA, goal)) is None and station.ran == []
    assert T.to_dict(garden)["code_project"] is None


@pytest.mark.asyncio
async def test_a_lead_is_told_where_it_works_and_that_you_watch(goal_world, monkeypatch):
    w = goal_world
    where = f"{PROJECTS}/keystone-inc"
    seen = {}

    async def ensure(db, owner, task):
        seen["goal"] = task.title
        return where
    monkeypatch.setattr(CP, "ensure", ensure)
    w.says("Design lead", [plan("Learn what Keystone wants", done=1), report("Done.")])
    await w.go(KEYSTONE)
    assert seen["goal"] == KEYSTONE
    told = w.told("Design lead")
    assert CP.project_lines(where, "alice") in told
