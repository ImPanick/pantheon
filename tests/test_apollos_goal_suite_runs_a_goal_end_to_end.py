# SPDX-License-Identifier: AGPL-3.0-or-later
"""Apollo's goal suite, on a scripted model: a goal runs end to end.

The owner's brief (2026-11-25): "Pressing go must spawn the lead, put tokens
through the model, produce a real plan, delegate, use the workstation, and
report to the board. Today it shows Working with 0 tokens, the plan is just
the goal, and nothing is handed off." And: "a goal suite of 3–5 real goals
(start with: update the workstation with apt and install Docker), run against
a mocked model in CI ... Apollo is done when the suite passes, not when it
looks finished."

These are those goals, in the suite's world (`tests/helpers/apollo_world.py`):
the real scheduler, agent loop, approval gate, `fleet` and `update_plan`
tools and Apollo's routes; a scripted model per agent; a recording
workstation. The same goals run against a real model with
`scripts/apollo_goal_suite.py`.
"""
from __future__ import annotations

import pytest

from tests.helpers.apollo_world import OWNER, bash, fleet, goal_world, plan, report  # noqa: F401

pytestmark = pytest.mark.asyncio

DOCKER = "Update the workstation with apt and install Docker"
LEAD_STEPS = ("Refresh the package lists with apt", "Install Docker from the Ubuntu archive",
              "Check docker --version and report")
OP_STEPS = ("Run apt-get update", "Install docker.io", "Check docker --version")
OPERATOR = {"name": "Workstation operator", "role": "Runs shell commands on the workstation",
            "steps": ["Run each command", "Report the output"], "tools": ["bash", "read_file"]}


def _cast_the_docker_goal(w):
    w.outputs.update({"docker --version": "Docker version 29.1.3, build 29.1.3-0ubuntu3",
                      "apt-get update": "Reading package lists... Done",
                      "apt-get install": "Setting up docker.io (29.1.3-0ubuntu3) ..."})
    w.says("Ops lead",
           [plan(*LEAD_STEPS),
            fleet("roster", need="run shell commands on the workstation"),
            fleet("delegate", lead=OPERATOR,
                  brief="Run apt-get update, install docker.io, and report docker --version."),
            "I handed the apt and Docker work to the Workstation operator.\n\n"
            + report("Handed the install to the Workstation operator; waiting on its report.")],
           [plan(*LEAD_STEPS, done=3),
            report("Docker 29.1.3 is installed on the workstation and apt is up to date.",
                   "The Workstation operator ran apt and installed docker.io.")])
    w.says("Workstation operator",
           [plan(*OP_STEPS),
            bash("sudo apt-get update"), plan(*OP_STEPS, done=1),
            bash("sudo DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io"),
            plan(*OP_STEPS, done=2),
            bash("docker --version"), plan(*OP_STEPS, done=3),
            report("Docker is installed: Docker version 29.1.3.",
                   "Ran apt-get update and installed docker.io from the Ubuntu archive.")])


async def test_the_docker_goal_plans_hands_off_works_the_workstation_and_reports(goal_world):
    w = goal_world
    _cast_the_docker_goal(w)
    tid = await w.go(DOCKER)

    goal = await w.task(tid)
    assert goal["state"] == "done", goal
    assert goal["outcome"] == "Docker 29.1.3 is installed on the workstation and apt is up to date."
    assert goal["lead_name"] == "Ops lead"

    # Tokens went through the model, and the board counts them on a local one.
    assert [h["who"] for h in w.heard if h["turn"] == 0] == [
        "Ops lead", "Workstation operator", "Ops lead"]
    assert goal["progress"]["tokens"] > 0 and goal["progress"]["runs"] == 2
    assert goal["spent_tokens"] == 0, "a local model spends nothing of the budget"

    # A real plan, as checkable steps, ticked as the lead ticked them.
    assert [s["text"] for s in goal["progress"]["plan"]] == list(LEAD_STEPS)
    assert goal["progress"]["plan_done"] == 3

    # Handed off: a teammate written for the job, on the goal's log.
    team = await w.team(tid)
    lead, operator = team["members"]
    assert (operator["lead_name"], operator["via"], operator["state"]) == (
        "Workstation operator", "delegate", "done")
    assert [m["kind"] for m in team["messages"]] == ["delegate", "report"]
    assert [s["text"] for s in operator["progress"]["plan"]] == list(OP_STEPS)
    assert operator["progress"]["plan_done"] == 3 and operator["progress"]["tokens"] > 0
    assert team["tokens"] == goal["progress"]["tokens"] + operator["progress"]["tokens"]

    # The workstation was used, in order, and nothing asked: Computer Use is on.
    assert w.commands() == ["sudo apt-get update",
                            "sudo DEBIAN_FRONTEND=noninteractive apt-get install -y docker.io",
                            "docker --version"]
    assert await w.cards() == []

    # One line when it is done, about the goal; the teammate's progress is the goal's log.
    assert [(who, meta.get("state")) for who, _line, meta in w.posted] == [(OWNER, "done")], w.posted
    assert w.posted[-1][1].startswith(f"Done: {DOCKER}.")
    assert w.posted[-1][2]["apollo_task_id"] == tid


async def test_the_lead_is_told_to_plan_first_that_the_workstation_is_real_and_how_to_hand_off(goal_world):
    w = goal_world
    _cast_the_docker_goal(w)
    await w.go(DOCKER)
    told = w.told("Ops lead")
    assert f"handed you: {DOCKER}" in told
    assert "Before anything else, call `update_plan`" in told
    assert f"{OWNER}'s own workstation, a real Linux computer" in told
    assert "Tick every step you finished before you report" in told
    # Its second run reads its team's report and the plan it left, and is told to carry on.
    again = w.told("Ops lead", run=1)
    assert "Docker is installed: Docker version 29.1.3." in again
    assert "The plan your earlier run on this left is in your context" in again
    assert "- [ ] Refresh the package lists with apt" in again
    # The teammate's brief is the lead's words: it reaches it as outside content.
    operator = w.told("Workstation operator")
    assert "Run apt-get update, install docker.io, and report docker --version." in operator
    assert "the brief Ops lead handed you" in operator


async def test_a_goal_the_lead_does_itself_needs_no_team(goal_world):
    w = goal_world
    steps = ("Check how full the disk is", "Find what is using it")
    w.outputs.update({"df -h": "/dev/vda1  80G  71G  9G  89% /",
                      "du -sh": "52G\t/home/alice/projects/renders"})
    w.says("Goal lead",
           [plan(*steps), bash("df -h /"), plan(*steps, done=1),
            bash("du -sh ~/projects/* | sort -h | tail -3"), plan(*steps, done=2),
            report("The disk is 89% full; ~/projects/renders holds 52G of it.")])
    tid = await w.go("Check the disk on the workstation and say what is using it")
    goal = await w.task(tid)
    assert goal["state"] == "done" and goal["lead_name"] == "Goal lead", goal
    assert goal["outcome"] == "The disk is 89% full; ~/projects/renders holds 52G of it."
    assert goal["progress"]["plan_done"] == 2 and goal["progress"]["runs"] == 1
    assert w.commands() == ["df -h /", "du -sh ~/projects/* | sort -h | tail -3"]
    assert await w.cards() == []
    team = await w.team(tid)
    assert len(team["members"]) == 1 and team["messages"] == []


async def test_the_runner_on_a_real_model_counts_what_ran_and_never_what_was_planned():
    """`scripts/apollo_goal_suite.py` judges a goal by its recorded steps. A
    plan is a step too, and its words are the goal's own ("Update with apt",
    "Check docker --version"), so a lead that only planned passed "apt ran"."""
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "apollo_goal_suite", Path(__file__).resolve().parent.parent / "scripts" / "apollo_goal_suite.py")
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)

    def step(tool, detail, output="", status="ok"):
        return {"tool": tool, "detail": detail, "status": status, "output": output}

    def judged(n, steps):
        rec = {"state": "done", "tokens": 900, "plan": ["a", "b"], "plan_done": 2, "steps": steps}
        return {c["check"]: c["ok"] for c in suite._judge(suite.GOALS[n - 1], rec)}

    planned = [step("update_plan", '{"steps": ["Run apt-get update", "Check docker --version"]}',
                    "Docker version to be checked"),
               step("fleet", '{"action": "delegate", "brief": "Run apt and report docker --version"}')]
    assert judged(1, planned) == {"it reads Done": True, "tokens went through the model": True,
                                  "the lead wrote a plan": True, "every plan step is ticked": True,
                                  "apt ran in the workstation": False, "docker --version answered": False}
    ran = planned + [step("bash", "sudo apt-get update", "Reading package lists... Done"),
                     step("bash", "docker --version", "Docker version 29.1.3, build 29.1.3-0ubuntu3")]
    assert all(judged(1, ran).values())
    # A command that failed, or was refused, did not run either.
    assert judged(1, planned + [step("bash", "sudo apt-get update", "E: lock", status="error")])[
        "apt ran in the workstation"] is False

    # Goal 4 asks for the file and for running it: writing it alone is half.
    wrote = [step("update_plan", '{"steps": ["Write hello.py", "Run hello.py"]}'),
             step("write_file", '{"path": "~/projects/apollo-suite/hello.py"}', "wrote 2 lines")]
    assert judged(4, wrote[:1])["hello.py was written"] is False
    half = judged(4, wrote)
    assert (half["hello.py was written"], half["hello.py was run with a command"]) == (True, False)
    assert all(judged(4, wrote + [step("bash", "python3 ~/projects/apollo-suite/hello.py", "3.12.3")]).values())
    assert judged(3, [step("update_plan", '{"steps": ["Write README.md"]}')])["README.md was written"] is False
    assert judged(2, [step("update_plan", '{"steps": ["Run df"]}')])["the disk was read with a command"] is False


def _runner():
    import importlib.util
    from pathlib import Path
    spec = importlib.util.spec_from_file_location(
        "apollo_goal_suite", Path(__file__).resolve().parent.parent / "scripts" / "apollo_goal_suite.py")
    suite = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(suite)
    return suite


async def test_the_runner_reads_every_line_of_what_ran_and_the_board_keeps_its_one_line(goal_world):
    """The board shows the first line of each call, and the last twelve. The
    runner judged from that same answer, so a goal whose lead ran two lines in
    one call ("cd ~/projects/apollo-suite", then "python3 hello.py") was
    reported NOT PASSED with the work done, and so was one whose apt call
    began with an `export`."""
    suite = _runner()
    w = goal_world
    hello = suite.goals_for("apollo-suite")[3]
    steps = ("Find the Python version", "Write hello.py", "Run it")
    w.outputs.update({"python3 --version": "Python 3.12.3", "hello.py": "3.12.3"})
    w.says("Writing lead",
           [plan(*steps), bash("python3 --version"), plan(*steps, done=1),
            bash("mkdir -p ~/projects/apollo-suite\ncd ~/projects/apollo-suite\n"
                 "printf 'import sys\\nprint(sys.version.split()[0])\\n' >> hello.py"),
            plan(*steps, done=2),
            *[bash(f"ls ~/projects/apollo-suite  # look {n}") for n in range(9)],
            bash("cd ~/projects/apollo-suite\npython3 hello.py"), plan(*steps, done=3),
            report("hello.py prints 3.12.3.")])
    tid = await w.go(hello["title"], brief=hello["brief"])
    goal = await w.task(tid)
    assert goal["state"] == "done", (goal.get("question"), goal.get("lead_name"), w.commands())

    board = await w.get(f"/api/apollo/tasks/{tid}/run")
    whole = await w.get(f"/api/apollo/tasks/{tid}/run?whole=1")
    assert len(board["steps"]) == 12 and len(whole["steps"]) > 12
    assert board["steps"][-2]["detail"] == "cd ~/projects/apollo-suite"
    assert whole["steps"][-2]["detail"] == "cd ~/projects/apollo-suite\npython3 hello.py"

    def judged(run):
        rec = {"state": goal["state"], "tokens": goal["progress"]["tokens"],
               "plan": goal["progress"]["plan"], "plan_done": goal["progress"]["plan_done"],
               "steps": suite._steps_of(run)}
        return {c["check"]: c["ok"] for c in suite._judge(hello, rec)}
    assert all(judged(whole).values()), judged(whole)
    assert judged(board)["hello.py was run with a command"] is False, "what the runner used to read"


async def test_every_goal_the_runner_starts_is_one_the_board_takes(goal_world):
    """The fourth goal's title was 130 characters, and a title is 120 at most:
    on a real model the runner reported "The goal could not be made (400)"
    for it before any model was asked anything."""
    from src.apollo import tasks as T
    suite = _runner()
    w = goal_world
    goals = suite.goals_for("apollo-suite-1202-0214")
    assert len(goals) == 5
    for goal in goals:
        assert len(goal["title"]) <= T.TITLE_MAX, goal["title"]
        asked = {"title": goal["title"], "start": False, **({"brief": goal["brief"]} if goal.get("brief") else {})}
        made = await w.post("/api/apollo/tasks", asked)
        assert made["title"] == goal["title"] and made["state"] != "done", made


async def test_the_runners_file_goals_work_in_a_folder_of_that_runs_own():
    """Writing over a file always asks first. The file goals named one fixed
    folder, so the second run of the suite on a machine was told to write the
    first run's README.md again, stopped on that card, and read NOT PASSED."""
    suite = _runner()
    first, second = suite.folder_for(1_800_000_000), suite.folder_for(1_800_000_000 + 3600)
    assert first != second and first.startswith("apollo-suite-")
    briefs = [g.get("brief") or "" for g in suite.goals_for(first)]
    assert [first in b for b in briefs] == [False, False, True, True, False]
    assert not any("{folder}" in b for b in briefs)
    assert all("apollo-suite" not in g["title"] for g in suite.GOALS), "a fixed folder in a title"
