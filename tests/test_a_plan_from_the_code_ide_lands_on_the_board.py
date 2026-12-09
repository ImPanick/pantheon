# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards phase three (`B2465`): a plan made in the Code IDE's Plan
mode lands on the project's board.

The owner's idea, 2026-12-09: "When talking to the LLM in the IDE with the
Plan mode flagged, the plan is also a Kanban board piece generated... Or
several as DevOps plans - this helps CI/CD immensely." Pinned here
(`src/boards/plans.py`, the plan gate in `static/js/codeChat.js`):
  * a plan's parts, each a heading with numbered steps, are cards with those
    steps as their checklist, and a plan with no such parts is one card;
  * the board is the one bound to the project's folder, made when missing;
  * filing a revised plan updates the same cards, keeping ticks, and archives
    a dropped part no one started;
  * the go-ahead hands the cards to the chat's agent in In progress, and the
    prompt names them so the build ticks them.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src.boards import plans as PL
from src.boards import service as S
from src.boards.errors import BoardRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, as_person, signed_in

ROOT = Path(__file__).resolve().parents[1]
ADA = S.Actor(ADMIN)
PROJECT = "/home/ada/projects/pantheon"

ONE = """I read the routes and the scheduler.

## Plan

1. Add the `pulse` module
2. Wire it into **app.py**
   - under the leader lease
3. Write the tests

Next step: none"""

DEVOPS = """### CI pipeline
1. Add a lint job
2. Cache pip between runs

### Deploy
1. Build the image
2. Push it to the registry
3. Roll out with Helm

### Risks
1. Cache poisoning
2. Flaky runners
"""


@pytest.fixture
def boards_db(apollo_db, monkeypatch):  # noqa: F811
    import routes.board_routes as board_routes
    monkeypatch.setattr(board_routes, "SessionLocal", apollo_db)
    return apollo_db


# ── reading a plan ───────────────────────────────────────────────────────────

def test_a_plan_under_one_heading_is_one_card_named_for_the_chat():
    parts = PL.parse(ONE, title="Boards pulse")
    assert len(parts) == 1
    assert parts[0]["title"] == "Boards pulse"
    assert parts[0]["steps"] == ["Add the pulse module", "Wire it into app.py", "Write the tests"]
    assert "under the leader lease" in parts[0]["body"], "the sub-points stay in the card's text"


def test_a_devops_plan_is_a_card_per_part_and_risks_are_not_a_part():
    parts = PL.parse(DEVOPS, title="Ship it")
    assert [p["title"] for p in parts] == ["CI pipeline", "Deploy"]
    assert [p["kind"] for p in parts] == ["ops", "ops"]
    assert parts[1]["steps"] == ["Build the image", "Push it to the registry", "Roll out with Helm"]


def test_numbered_steps_with_no_heading_are_one_card_and_prose_is_none():
    assert PL.parse("1. one\n2. two", title="Loose")[0]["title"] == "Loose"
    assert PL.parse("Just a thought, no steps.") == []
    assert PL.parse("1. only one step") == []


# ── filing it ────────────────────────────────────────────────────────────────

def test_the_plan_lands_on_the_projects_board_made_for_it(boards_db):
    db = boards_db()
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=DEVOPS, title="Ship it")
    db.commit()
    board = PL.board_for_project(db, ADA, PROJECT, make=False)
    assert board is not None and board.name == "pantheon" and board.project_path == PROJECT
    assert [c["title"] for c in got["cards"]] == ["CI pipeline", "Deploy"]
    view = S.card_view(db, ADA, got["cards"][1]["id"])
    assert view["column"] == "backlog" and view["labels"] == ["plan"] and view["kind"] == "ops"
    assert [a["text"] for a in view["acceptance"]] == ["Build the image", "Push it to the registry",
                                                       "Roll out with Helm"]
    again = PL.file_plan(db, ADA, project=PROJECT, session="s2", text=ONE, title="Pulse")
    db.commit()
    assert again["board"] == board.id, "one board per project"


def test_a_revised_plan_updates_its_cards_keeps_ticks_and_drops_an_unstarted_part(boards_db):
    db = boards_db()
    first = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=DEVOPS)
    db.commit()
    ci, deploy = (c["id"] for c in first["cards"])
    S.update_card(db, ADA, ci, {"acceptance": [{"text": "Add a lint job", "done": True},
                                               {"text": "Cache pip between runs", "done": False}]})
    db.commit()
    revised = DEVOPS.split("### Deploy")[0] + "3. Run the tests in parallel\n"
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=revised)
    db.commit()
    assert [c["id"] for c in got["cards"]] == [ci]
    ticks = {a["text"]: a["done"] for a in S.card_view(db, ADA, ci)["acceptance"]}
    assert ticks == {"Add a lint job": True, "Cache pip between runs": False,
                     "Run the tests in parallel": False}
    assert got["archived"] and S.card_view(db, ADA, deploy)["archived"] is True


def test_only_the_person_files_or_starts_a_plan(boards_db):
    db = boards_db()
    chat = S.Actor(ADMIN, agent="chat")
    with pytest.raises(BoardRefused):
        PL.file_plan(db, chat, project=PROJECT, session="s1", text=ONE)
    with pytest.raises(BoardRefused):
        PL.start_plan(db, chat, project=PROJECT, session="s1")
    with pytest.raises(BoardRefused):
        PL.file_plan(db, ADA, project=PROJECT, session="s1", text="No steps here.")


def test_the_go_ahead_hands_the_cards_to_the_chat_in_progress(boards_db):
    db = boards_db()
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=DEVOPS)
    db.commit()
    go = PL.start_plan(db, ADA, project=PROJECT, session="s1")
    db.commit()
    assert go["cards"] == [c["ref"] for c in got["cards"]] and go["held"] == []
    for c in got["cards"]:
        view = S.card_view(db, ADA, c["id"])
        assert view["column"] == "in_progress" and view["delegate"] == "chat"
    chat = S.Actor(ADMIN, agent="chat")
    S.update_card(db, chat, got["cards"][0]["id"],
                  {"acceptance": [{"text": "Add a lint job", "done": True},
                                  {"text": "Cache pip between runs", "done": True}]})
    S.move_card(db, chat, got["cards"][0]["id"], "review")
    db.commit()
    assert S.card_view(db, ADA, got["cards"][0]["id"])["column"] == "review"
    assert PL.start_plan(db, ADA, project="/nowhere", session="s1") == {"key": None, "cards": [], "held": []}


def test_a_full_in_progress_column_holds_the_card_and_says_why(boards_db):
    db = boards_db()
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=DEVOPS)
    board = PL.board_for_project(db, ADA, PROJECT, make=False)
    col = S.column_for(db, board, "in_progress")
    S.update_column(db, ADA, board.id, col.id, {"wip_limit": 1})
    db.commit()
    go = PL.start_plan(db, ADA, project=PROJECT, session="s1")
    assert len(go["held"]) == 1 and go["held"][0].startswith(got["cards"][1]["ref"])


# ── the routes ───────────────────────────────────────────────────────────────

def test_the_routes_file_a_plan_and_start_it(boards_db, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.board_routes as board_routes
    manager = signed_in(monkeypatch, tmp_path / "auth")
    app = as_person(FastAPI(), ADMIN, auth_manager=manager)
    app.include_router(board_routes.setup_board_routes())
    c = TestClient(app)
    got = c.post("/api/boards/plans", json={"project": PROJECT, "session": "s1", "text": ONE,
                                            "title": "Pulse"}).json()
    assert got["key"] and got["cards"][0]["title"] == "Pulse" and got["cards"][0]["steps"] == 3
    go = c.post("/api/boards/plans/go", json={"project": PROJECT, "session": "s1"}).json()
    assert go["cards"] == [got["cards"][0]["ref"]]
    bad = c.post("/api/boards/plans", json={"project": PROJECT, "session": "s1", "text": "nothing"})
    assert bad.status_code == 400


# ── the Code page ────────────────────────────────────────────────────────────

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _run(expr: str):
    script = ("import * as M from './static/js/codeChatModel.js';"
              f"console.log(JSON.stringify({expr}));")
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


@needs_node
def test_the_note_and_the_go_ahead_name_the_cards():
    assert _run("M.planBoardLine({cards: [{ref: 'PAN-3'}]})") == "On the board as PAN-3."
    assert _run("M.planBoardLine({cards: [{ref: 'PAN-3'}, {ref: 'PAN-4'}]})") == \
        "On the board as 2 cards: PAN-3, PAN-4."
    assert _run("M.planBoardLine({cards: []})") == ""
    assert _run("M.planGoPrompt([])") == _run("M.PLAN_GO_PROMPT"), "no board, the go-ahead as before"
    go = _run("M.planGoPrompt(['PAN-3', 'PAN-4'])")
    assert go.startswith(_run("M.PLAN_GO_PROMPT")) and "PAN-3, PAN-4" in go and "`board` tool" in go


def test_the_plan_gate_files_the_plan_and_the_go_ahead_starts_it():
    src = (ROOT / "static" / "js" / "codeChat.js").read_text(encoding="utf-8")
    gate = src[src.index("function _paintGate("):src.index("async function _filePlan(")]
    assert "_filePlan();" in gate, "a finished plan goes on the board when the gate shows"
    filing = src[src.index("async function _filePlan("):src.index("function _chatTitle(")]
    assert "'/api/boards/plans'" in filing and "key === _planFiled" in filing, "once per plan text"
    approve = src[src.index("async function _approvePlan("):src.index("function _revisePlan(")]
    assert "'/api/boards/plans/go'" in approve and "M.planGoPrompt(refs)" in approve
