# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P19 (`B2433`): the Code window follows an agent to its project,
leaves system folders out of the projects it lists, and lets the person back
out of a project to all of them.

The owner, 2026-12-05: *"when an agent is in-work it should auto populate in
the IDE (if not already, when another project is already in view, and the
agent starts whole new separate project,... the user should be given a notice
in the IDE 'Would you like to switch to the new Project {project name}' with
routing.)"*, *"some system files are visible in the IDE for project folder
discovery"* and *"when you have one project loaded, there's no way to back out
and view other projects"*.
"""

from __future__ import annotations

import asyncio
import re
from pathlib import Path

import pytest

from src import code_focus as CF
from src.agent_tools.workstation_tools import is_system_folder

ROOT = Path(__file__).resolve().parents[1]
JS = (ROOT / "static/js/codeWindow.js").read_text(encoding="utf-8")
CSS = (ROOT / "static/style.css").read_text(encoding="utf-8")
ROUTES = (ROOT / "routes/code_routes.py").read_text(encoding="utf-8")
TOOLS = (ROOT / "src/agent_tools/workstation_tools.py").read_text(encoding="utf-8")

HOME = "/home/ann"
ROOTS = ["/projects/ann", "/home/ann/projects"]


@pytest.fixture(autouse=True)
def _clean():
    CF._reset_for_tests()
    yield
    CF._reset_for_tests()


# ── which project a tool worked in ──────────────────────────────────────────

def test_a_picked_project_folder_is_the_project():
    assert CF.project_of(workspace="/home/ann/projects/site", home=HOME, roots=ROOTS,
                         paths=[]) == "/home/ann/projects/site"


def test_a_file_written_under_the_projects_folder_names_its_project():
    """Apollo's lead works from the projects folder: the file it writes says
    which project it started (the owner's keystone-inc)."""
    assert CF.project_of(workspace="/projects/ann", home=HOME, roots=ROOTS,
                         paths=["/projects/ann/keystone-inc/index.html"]) == "/projects/ann/keystone-inc"
    assert CF.project_of(workspace=None, home=HOME, roots=ROOTS,
                         paths=["/home/ann/projects/blog/src/a.py"]) == "/home/ann/projects/blog"


def test_a_shell_that_ended_in_a_project_names_it():
    assert CF.project_of(workspace=HOME, home=HOME, roots=ROOTS,
                         paths=["/home/ann/projects/api"]) == "/home/ann/projects/api"


def test_the_home_a_root_or_a_dot_folder_is_no_project():
    assert CF.project_of(workspace=HOME, home=HOME, roots=ROOTS, paths=["/home/ann/notes.txt"]) is None
    assert CF.project_of(workspace=None, home=HOME, roots=ROOTS, paths=["/projects/ann"]) is None
    assert CF.project_of(workspace=None, home=HOME, roots=ROOTS,
                         paths=["/home/ann/projects/.cache/x"]) is None
    assert CF.project_of(workspace=None, home=HOME, roots=ROOTS, paths=["relative/x"]) is None


# ── the record the window reads ─────────────────────────────────────────────

def test_the_latest_project_is_kept_per_person_and_never_shared():
    CF.note("ann", "/home/ann/projects/site", agent="a1", name="Ops lead",
            path="/home/ann/projects/site/index.html", now=1000.0)
    CF.note("bob", "/home/bob/projects/other", now=1000.0)
    got = CF.latest("ann", now=1001.0)
    assert got["project"] == "/home/ann/projects/site"
    assert got["name"] == "site"
    assert got["agent_name"] == "Ops lead"
    assert got["path"] == "index.html"
    assert CF.latest("bob", now=1001.0)["project"] == "/home/bob/projects/other"
    assert CF.latest("carol", now=1001.0) is None


def test_only_a_newer_and_fresh_record_comes_back():
    rec = CF.note("ann", "/home/ann/projects/site", now=1000.0)
    assert CF.latest("ann", since=rec["seq"], now=1001.0) is None
    assert CF.latest("ann", since=0, now=1000.0 + CF.FRESH_S + 1) is None
    newer = CF.note("ann", "/home/ann/projects/two", now=1002.0)
    assert CF.latest("ann", since=rec["seq"], now=1003.0)["seq"] == newer["seq"]


def test_an_agent_without_a_name_is_the_agent():
    assert CF.note("ann", "/home/ann/projects/site")["agent_name"] == "The agent"
    assert CF.note("ann", "") is None
    assert CF.note(None, "/x") is None


def test_every_workstation_tool_notes_its_project():
    """The one path every agent's tool takes in the workstation notes it, after
    the tool ran, and a failure there never stops the tool."""
    body = TOOLS[TOOLS.index("async def run_in_workstation("):]
    body = body[:body.index("\nasync def ") if "\nasync def " in body[10:] else len(body)]
    assert "await _note_focus(st, owner, agent, daemon, result)" in body
    note = TOOLS[TOOLS.index("async def _note_focus("):TOOLS.index("async def _live_turn(")]
    assert "except Exception" in note and "logger.info" in note


def test_the_route_answers_for_the_caller_only():
    route = ROUTES[ROUTES.index('@router.get("/focus")'):ROUTES.index('@router.get("/goals")')]
    assert "owner = require_user(request)" in route
    assert "CF.latest(owner" in route


# ── system folders ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("name", ["lost+found", "snap", "thinclient_drives", "$RECYCLE.BIN",
                                  "System Volume Information", "node_modules", "__pycache__",
                                  ".git", "~$draft"])
def test_a_system_folder_is_not_a_project(name):
    assert is_system_folder(name)


@pytest.mark.parametrize("name", ["keystone-inc", "Documents", "site", "Music-player"])
def test_a_persons_folder_is_kept(name):
    assert not is_system_folder(name)


def test_media_folders_are_left_out_only_in_the_home():
    assert is_system_folder("Pictures", in_home=True)
    assert not is_system_folder("Pictures")


def test_the_project_list_leaves_system_folders_out():
    from routes.code_routes import workstation_projects

    class Client:
        async def list(self, account, root):
            return {"path": root, "entries": [
                {"path": "keystone-inc", "type": "dir"}, {"path": "lost+found", "type": "dir"},
                {"path": "snap", "type": "dir"}, {"path": "notes.txt", "type": "file"}]}

    got = asyncio.run(workstation_projects(Client(), "ann", ["/home/ann/projects"]))
    assert [p["name"] for p in got] == ["keystone-inc"]


def test_the_folder_picker_leaves_system_folders_out():
    src = (ROOT / "routes/workspace_routes.py").read_text(encoding="utf-8")
    body = src[src.index("async def _browse_workstation("):src.index("async def _vet_workstation(")]
    assert "is_system_folder(" in body and "in_home=target == home" in body


# ── the window ──────────────────────────────────────────────────────────────

def _fn(name: str) -> str:
    start = JS.index(name)
    nxt = re.search(r"\n(?:async )?function ", JS[start + 10:])
    return JS[start:start + 10 + (nxt.start() if nxt else len(JS))]


def test_the_window_asks_for_the_agents_project_while_it_is_open():
    loop = _fn("async function _focusLoop(")
    assert "/api/code/focus?since=" in loop
    assert "while (_win === win)" in loop and "document.hidden" in loop
    assert "_focusLoop(_win);" in JS


def test_with_nothing_open_the_agents_project_opens():
    follow = _fn("async function _followTo(")
    assert "if (!_project) {" in follow
    assert "await _setProject(got.project);" in follow
    assert "_open(got.path)" in follow


def test_with_another_project_open_the_person_is_asked_to_switch():
    offer = _fn("function _offerSwitch(")
    assert "Would you like to switch to the new project ${got.name}?" in offer
    assert "'Switch'" in offer and "await _setProject(got.project);" in offer
    assert "'Not now'" in offer and "_focusDeclined.add(got.project)" in offer
    assert "_focusDeclined.has(got.project)" in _fn("async function _followTo(")
    assert ".cde-switch {" in CSS and ".cde-switch[hidden] { display: none; }" in CSS


def test_a_project_can_be_closed_back_to_all_projects():
    assert "_ibtn('back', 'All projects', () => _closeProject(), 'cde-project-back')" in JS
    assert "_prop(_win.backBtn, 'hidden', !_project);" in JS   # `B2605`: written only when it changes
    assert "['Close project (back to all projects)', '', () => _closeProject()]" in JS
    close = _fn("async function _closeProject(")
    assert "await _mayLeave()" in close and "_project = '';" in close and "_reset();" in close
    # Leaving keeps the unsaved-changes question it always had.
    assert "if (!(await _mayLeave())) return;" in _fn("async function _setProject(")
    assert ".cde-project-back[hidden] { display: none; }" in CSS


# ── a folder that holds projects is never opened as one ────────────────────

def test_the_projects_list_names_the_folders_that_hold_projects():
    route = ROUTES[ROUTES.index('async def code_projects('):ROUTES.index('@router.get("/file")')]
    assert '"roots": roots' in route


def test_the_window_never_opens_a_folder_that_holds_projects():
    real = _fn("async function _realProject(")
    assert "if (!_isHolder(project)) return project;" in real
    assert "That folder holds your projects. Pick one of them to open." in real
    # Every way in goes through it: reopening, starting, and a link to a file.
    assert "await _realProject(opts.project, opts.path)" in JS
    assert "if (project) project = await _realProject(project, path);" in JS
    assert ".find((p) => !_isHolder(p))" in JS
    assert "!_isHolder(p)).slice(0, 8)" in JS
