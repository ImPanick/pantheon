# SPDX-License-Identifier: AGPL-3.0-or-later
"""The owner's audit, 2026-12-12: "The LLM's can't use the Boards tools because
they don't exist.. Run an audit of all tools/skills etc, and make sure Pantheon
ships fully functional out of the box."

His screenshot: the Code page's build was told to tick KI-1 "with the `board`
tool", and answered "The board tool isn't among my available tools this
turn". The tool was registered everywhere; it never reached the turns that
needed it. Pinned here:

  * a chat whose agent holds unfinished plan cards keeps `board` on every
    turn, the workspace's coding turns included, and is told which cards;
  * a goal started from a card gets `board` in its run's kit, as its brief
    tells it to work the card with it;
  * a native or JSON call named `code` reaches the Code drive, not `python`;
  * the board's action spellings are one table for the gate and the tool, and
    an update that names nothing it can change says so;
  * what the handlers read is in the schemas (browser notes, research knobs,
    debug, calendar duration, Apollo's sub-task), and the prompt names real
    routes and actions;
  * voiding a ledger line keeps it, and `app_api` cannot act as the person on
    boards and groups.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from src.boards import goals as G
from src.boards import plans as PL
from src.boards import service as S
from src.boards import tool as BT
from src.boards.errors import BoardRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, MEMBER

ROOT = Path(__file__).resolve().parents[1]
ADA = S.Actor(ADMIN)
PROJECT = "/home/ada/projects/keystone"

PLAN = """### Known issues
1. Fix the login redirect
2. Add a regression test

### Release
1. Bump the version
2. Tag the build
"""


@pytest.fixture
def boards_db(apollo_db, monkeypatch):  # noqa: F811
    import routes.board_routes as board_routes
    monkeypatch.setattr(board_routes, "SessionLocal", apollo_db)
    return apollo_db


def _src(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


# ── a chat working plan cards keeps `board` ─────────────────────────────────

def test_a_chat_holds_its_started_plan_cards_and_no_other_chats(boards_db):
    db = boards_db()
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=PLAN)
    PL.file_plan(db, ADA, project=PROJECT, session="s2", text=PLAN)
    db.commit()
    assert PL.held_in_chat(db, ADMIN, "s1") == [], "filed is not started: nothing is held yet"
    PL.start_plan(db, ADA, project=PROJECT, session="s1")
    db.commit()
    held = PL.held_in_chat(db, ADMIN, "s1")
    assert [h["ref"] for h in held] == [c["ref"] for c in got["cards"]]
    assert all(h["column"] == "in_progress" for h in held)
    assert PL.held_in_chat(db, ADMIN, "s2") == []
    assert PL.held_in_chat(db, MEMBER, "s1") == [], "another person's chat holds nothing of Ada's"
    assert PL.held_in_chat(db, ADMIN, None) == []


def test_a_done_card_is_no_longer_held(boards_db):
    db = boards_db()
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=PLAN)
    PL.start_plan(db, ADA, project=PROJECT, session="s1")
    db.commit()
    S.move_card(db, ADA, got["cards"][0]["id"], "done")
    db.commit()
    assert [h["ref"] for h in PL.held_in_chat(db, ADMIN, "s1")] == [got["cards"][1]["ref"]]


def test_the_note_names_the_cards_and_how_to_tick_them():
    cards = [{"ref": "KI-1", "title": "Known issues", "column": "in_progress"}]
    note = PL.held_note(cards)
    assert "KI-1: Known issues (in progress)" in note
    assert '{"action": "tick", "card": "KI-1", "item": 1}' in note
    assert '"column": "review"' in note
    assert PL.held_note([]) == ""
    msgs = [{"role": "system", "content": "s"}, {"role": "user", "content": "a"},
            {"role": "assistant", "content": "b"}, {"role": "user", "content": "Continue until done"}]
    out = PL.with_note(msgs, {"role": "user", "content": "NOTE"})
    assert [m["content"] for m in out] == ["s", "a", "b", "NOTE", "Continue until done"]
    assert len(msgs) == 4, "the caller's list is not changed"


def test_the_noted_actions_are_ones_the_tool_runs(boards_db):
    db = boards_db()
    got = PL.file_plan(db, ADA, project=PROJECT, session="s1", text=PLAN)
    PL.start_plan(db, ADA, project=PROJECT, session="s1")
    db.commit()
    ref = got["cards"][0]["ref"]
    db.close()
    # The chat's agent (`actor_for` → "chat") ticks and moves the card it holds.
    out = asyncio.run(BT.board(json.dumps({"action": "tick", "card": ref, "item": 1}),
                               owner=ADMIN, session_id="s1"))
    assert out["exit_code"] == 0 and out["output"] == "1 of 2 acceptance lines done.", out
    out = asyncio.run(BT.board(json.dumps({"action": "move", "card": ref, "column": "review"}),
                               owner=ADMIN, session_id="s1"))
    assert out["exit_code"] == 0 and "review" in out["output"], out


def test_the_chat_route_pins_board_and_adds_the_note_when_cards_are_held():
    src = _src("routes/chat_routes.py")
    assert "_plans.held_in_chat(_hdb, _user, session)" in src
    assert '| ({"board"} if _held_cards else set())) or None,' in src
    assert '"Board cards this chat holds", _plans.held_note(_held_cards)' in src
    # A summoned agent keeps exactly its own kit.
    assert "if not _summoned and _user and session:" in src


def test_a_pin_outlives_the_workspace_turns_own_tool_set():
    src = _src("src/agent_loop.py")
    replaced = src.index("_relevant_tools = set(_WORKSPACE_TERMINUS_TOOLS)")
    assert replaced < src.index("_relevant_tools |= _turn_pinned_tools")


# ── a goal from a card gets `board` ─────────────────────────────────────────

def test_a_goal_from_a_card_works_it_and_a_plain_goal_does_not(boards_db):
    from src.apollo import tasks as T
    db = boards_db()
    b = S.create_board(db, ADA, name="Pantheon")
    S.add_card(db, ADA, b.id, title="Renew the cert", acceptance=["cert renewed", "site loads"])
    db.commit()
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=lambda owner, text: None)
    db.commit()
    assert G.works_a_card(db, got["goal"].id)
    plain = T.create(db, ADMIN, title="Plan a trip", brief="Plan a trip")
    db.commit()
    assert not G.works_a_card(db, plain.id)
    assert not G.works_a_card(db, None)
    assert "action tick, card PAN-1" in got["goal"].brief


def test_the_run_kit_adds_board_for_a_goal_that_works_a_card():
    runtime = _src("src/agents/runtime.py")
    assert 'if _apollo.get("card") and "board" not in tools:' in runtime
    assert '"card": _works_a_card(db, task.id)' in _src("src/apollo/runs.py")


# ── `code` is the Code drive's ──────────────────────────────────────────────

def test_a_call_named_code_reaches_the_code_drive_not_python():
    from src.tool_parsing import _TOOL_NAME_MAP
    from src.tool_schemas import dispatch_name_for, function_call_to_tool_block
    assert "code" not in _TOOL_NAME_MAP
    assert dispatch_name_for("code") == "code"
    block = function_call_to_tool_block("code", json.dumps({"action": "open", "project": "keystone-inc"}))
    assert block is not None and block.tool_type == "code", block
    assert function_call_to_tool_block("python", json.dumps({"code": "print(1)"})).tool_type == "python"


# ── the board's spellings and updates ───────────────────────────────────────

def test_the_gate_and_the_board_read_one_table_of_spellings():
    from src.tool_capabilities import _ACTION_ALIASES, _action_from_content
    for said, meant in _ACTION_ALIASES["board"].items():
        assert BT.parse(json.dumps({"action": said}))["action"] == meant
        assert _action_from_content("board", json.dumps({"action": said})) == meant
        assert meant in BT.ACTIONS


def test_an_update_that_names_nothing_says_so(boards_db):
    db = boards_db()
    b = S.create_board(db, ADA, name="Pantheon")
    S.add_card(db, ADA, b.id, title="Ship")
    db.commit()
    db.close()
    out = asyncio.run(BT.board('{"action": "update", "card": "PAN-1", "colour": "red"}', owner=ADMIN))
    assert out["exit_code"] == 1 and "Nothing to change" in out["error"], out


def test_every_argument_the_board_reads_is_in_its_schema():
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    props = next(f["function"]["parameters"]["properties"] for f in FUNCTION_TOOL_SCHEMAS
                 if f["function"]["name"] == "board")
    for key in ("due", "assignee", "mine", "name", "project", "start"):
        assert key in props, key


# ── what the handlers read is in the schemas ────────────────────────────────

@pytest.mark.parametrize("tool,keys", [
    ("agent_browser", ("notes", "declined", "said")),
    ("debug", ("thread", "stop_at_entry")),
    ("manage_calendar", ("duration",)),
    ("apollo", ("parent_id",)),
])
def test_a_handlers_arguments_are_offered(tool, keys):
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    fn = next(f["function"] for f in FUNCTION_TOOL_SCHEMAS if f["function"]["name"] == tool)
    for key in keys:
        assert key in fn["parameters"]["properties"], (tool, key)


def test_the_browser_offers_the_note_actions_its_answers_ask_for():
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    fn = next(f["function"] for f in FUNCTION_TOOL_SCHEMAS if f["function"]["name"] == "agent_browser")
    assert {"notes", "note_done"} <= set(fn["parameters"]["properties"]["action"]["enum"])


def test_the_prompt_names_real_gallery_routes_and_every_fleet_and_notes_action():
    loop = _src("src/agent_loop.py")
    schemas = _src("src/tool_schemas.py")
    routes = _src("routes/gallery/gallery_routes.py")
    assert "/api/gallery/list" not in loop and "/api/gallery/list" not in schemas
    assert '@router.get("/api/gallery/library"' in routes
    assert "roster|delegate|ask|escalate|propose_agent|research" in loop
    assert "`search` (query), `view` (id: the whole note)" in loop
    assert 'open/show/read my notes\\" or' not in loop


# ── money and doors ─────────────────────────────────────────────────────────

def test_voiding_a_ledger_line_keeps_it_marked_void(apollo_db, monkeypatch):  # noqa: F811
    import src.tools.ledger as L
    added = asyncio.run(L.do_ledger_table(json.dumps({"action": "add", "kind": "bill", "amount": 40,
                                                      "date": "2026-12-01", "counterparty": "Gas co"}),
                                          owner=ADMIN))
    assert added["exit_code"] == 0, added
    row_id = added["id"]
    out = asyncio.run(L.do_ledger_table(json.dumps({"action": "void", "id": row_id}), owner=ADMIN))
    assert out["exit_code"] == 0, out
    listed = asyncio.run(L.do_ledger_table(json.dumps({"action": "list", "status": "void"}), owner=ADMIN))
    assert "Gas co" in json.dumps(listed), listed


@pytest.mark.parametrize("method,path", [
    ("POST", "/api/boards/cards/c1/move"),
    ("PATCH", "/api/boards/b1"),
    ("DELETE", "/api/boards/b1/columns/x"),
    ("POST", "/api/groups/g1/members"),
    ("DELETE", "/api/groups/g1"),
])
def test_app_api_cannot_act_as_the_person_on_boards_or_groups(method, path):
    from src.tools.system import do_app_api
    out = asyncio.run(do_app_api(json.dumps({"path": path, "method": method}), owner=ADMIN))
    assert out["exit_code"] == 1, out
    assert ("keeps me to the cards I hold" in out["error"]
            or "with the `collab` tool" in out["error"]), out
