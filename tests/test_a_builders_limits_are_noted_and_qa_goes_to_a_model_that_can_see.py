# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards phase five (`B2465`): QA by eye goes to a model that can see.

The owner's ask, 2026-12-10: "When a software enters a QA state, it should be
verified what limitations the LLM has (if no visual based training.. it should
annotate that) - which would then pass the task (QA Testing) back to Apollo to
select a model with vision to be able to run the application/software in
conjunction with hand-off from the LLM that built it (can be done via docs,
and preferred this way due to the limitations on some machines - we don't
want to overload the machine)".
Pinned here (`src/boards/qa.py`, the pulse's QA round, the route and drawer):
  * a card its goal put in Review has its builder checked for sight once per
    goal, by Pantheon asking the endpoint, and the answer noted on the card;
    unknown counts as can't see;
  * the builder is asked for a QA hand-off and the card keeps it as a
    document, so the tester works after the builder, never beside it;
  * on Suggest and Auto a builder that can't see files a QA sub-card with the
    hand-off as its brief, a tester lead and the vision model proposed; on
    Off only the note is written and a person hands QA on;
  * with no model that can see, it says where to set one.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from src.boards import goals as G
from src.boards import qa as Q
from src.boards import service as S
from src.boards.errors import BoardRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, as_person, signed_in

ROOT = Path(__file__).resolve().parents[1]
ADA = S.Actor(ADMIN)
CHAT = S.Actor(ADMIN, agent="chat")
BUILDER = ("http://lmstudio:1234/v1/chat/completions", "qwen/qwen3-coder-30b")
SEER = ("http://lmstudio:1234/v1/chat/completions", "google/gemma-3-27b")
REPORT = ("Added the export button and its route.\n\n## QA hand-off\nWhat changed: an Export button "
          "on the notes page.\nHow to run it: docker compose up, open localhost:8000/notes.\n"
          "What to check: the button shows, and a press downloads notes.md.")


def _no_writer(owner, text):
    return None


@pytest.fixture
def qa_db(apollo_db, monkeypatch):  # noqa: F811
    """A builder on a text-only model and a vision model in Settings."""
    import routes.board_routes as board_routes
    monkeypatch.setattr(board_routes, "SessionLocal", apollo_db)
    monkeypatch.setattr("src.boards.pulse.nudge", lambda: None)
    state = {"builder": BUILDER, "sees": {BUILDER[1]: False, SEER[1]: True},
             "vision": SEER, "fallbacks": [], "unlisted": set(), "picked": [],
             "report": REPORT, "vision_enabled": True}
    monkeypatch.setattr("src.apollo.runs.goal_model",
                        lambda db, owner, task: (state["builder"][0], state["builder"][1], True))
    monkeypatch.setattr("src.chat_helpers.vision_answer",
                        lambda model, url="": state["sees"].get(model))
    monkeypatch.setattr(Q, "_final_report", lambda db, goal: state["report"])

    def resolve(configured, owner=None):
        if not state["vision"]:
            raise ValueError("No vision model available")
        return state["vision"][0], state["vision"][1], {}
    monkeypatch.setattr("src.document_processor._resolve_vl_model", resolve)
    monkeypatch.setattr("src.settings.load_settings",
                        lambda: {"vision_enabled": state["vision_enabled"], "vision_model": ""})
    monkeypatch.setattr("src.endpoint_resolver.resolve_vision_fallback_candidates",
                        lambda owner=None: [(u, m, {}) for u, m in state["fallbacks"]])
    monkeypatch.setattr("src.endpoint_resolver.usable_model_problem",
                        lambda url, model, owner=None, then="", db=None, **kw:
                        "not listed" if model in state["unlisted"] else "")

    def pick(db, owner, task, url, model):
        state["picked"].append((url, model))
    monkeypatch.setattr("src.apollo.runs.pick_model", pick)
    # the shared model loader: what has to unload before the tester loads
    state["swap"] = ""
    state["swap_asked"] = []

    def plan(url, model, **kw):
        state["swap_asked"].append((url, model))
        return {"model": model, "say": state["swap"]}
    monkeypatch.setattr("src.model_swap.plan", plan)
    state["db"] = apollo_db
    return state


def _built(db, *, autopilot="off", title="Export notes"):
    """A board with one card whose goal is done, so the card is in Review."""
    from src.apollo import tasks as T
    b = S.create_board(db, ADA, name="Pantheon", key="PAN", autopilot=autopilot)
    db.commit()
    S.add_card(db, ADA, b.id, title=title, acceptance=["a press downloads notes.md"])
    db.commit()
    got = G.delegate(db, ADA, "PAN-1", start=False, pick=_no_writer)
    db.commit()
    T.set_state(got["goal"], "done", outcome="Export added")
    db.commit()
    assert S._column_kind(db, got["card"]) == "review"
    return b, got["card"], got["goal"]


def _pulse(db, board):
    from src.boards import pulse
    db.refresh(board)
    out = pulse.pass_board(db, board)
    db.commit()
    return out


def test_the_builder_is_asked_for_a_hand_off_and_a_tester_is_not(qa_db):
    db = qa_db["db"]()
    b, card, goal = _built(db)
    assert G.HANDOFF_ASK in goal.brief and "“QA hand-off”" in goal.brief
    assert "What changed" in G.HANDOFF_ASK and "How to run it" in G.HANDOFF_ASK
    S.update_board(db, ADA, b.id, {"autopilot": "suggest"})
    db.commit()
    _pulse(db, b)
    qa_goal = G.delegate(db, ADA, "PAN-2", start=False, pick=_no_writer)["goal"]
    assert G.HANDOFF_ASK not in qa_goal.brief, "a tester reports what it saw"


def test_a_text_only_builder_is_noted_once_and_an_off_board_files_nothing(qa_db):
    db = qa_db["db"]()
    b, card, goal = _built(db)
    out = _pulse(db, b)
    assert out["checked"] == [card.id] and out["handed"] == []
    qa = S.card_view(db, ADA, card.id)["qa"]
    assert qa["sees"] is False and "qwen3-coder-30b" in qa["words"] and "can't see" in qa["words"]
    assert qa["handoff"].startswith("## QA hand-off") and "Added the export" not in qa["handoff"]
    assert qa["can_hand"] is True and qa["qa_card"] is None
    assert _pulse(db, b)["checked"] == [], "once per goal"
    assert S.card_view(db, ADA, card.id)["sub_cards"] == []


def test_on_suggest_a_blind_builder_hands_qa_to_the_vision_model(qa_db):
    db = qa_db["db"]()
    b, card, goal = _built(db, autopilot="suggest")
    out = _pulse(db, b)
    assert len(out["handed"]) == 1
    view = S.card_view(db, ADA, "PAN-2")
    assert view["title"] == "QA: Export notes" and view["column"] == "ready"
    assert view["labels"] == ["qa"] and view["source"] == "qa"
    assert "localhost:8000/notes" in view["body"], "the hand-off is the tester's brief"
    p = view["proposal"]
    assert p["lead"]["name"] == "QA tester" and "computer" in p["lead"]["tools"]
    assert "write_file" not in p["lead"]["tools"] and "edit_file" not in p["lead"]["tools"]
    assert (p["model"], p["endpoint_url"]) == (SEER[1], SEER[0]) and "gemma-3-27b" in p["why"]
    parent = S.card_view(db, ADA, card.id)
    assert parent["qa"]["qa_card"]["ref"] == "PAN-2" and parent["qa"]["can_hand"] is False
    assert [s["ref"] for s in parent["sub_cards"]] == ["PAN-2"]
    # Its own goal finishing asks for no QA of the QA.
    from src.apollo import tasks as T
    got = G.delegate(db, ADA, "PAN-2", start=False, pick=_no_writer)
    assert qa_db["picked"] == [(SEER[0], SEER[1])], "the tester runs on the model that can see"
    db.commit()
    T.set_state(got["goal"], "done", outcome="All checks pass")
    db.commit()
    assert _pulse(db, b)["checked"] == []


def test_a_builder_that_can_see_is_noted_and_left_to_review(qa_db):
    qa_db["builder"] = SEER
    db = qa_db["db"]()
    b, card, goal = _built(db, autopilot="auto")
    out = _pulse(db, b)
    assert out["checked"] == [card.id] and out["handed"] == []
    qa = S.card_view(db, ADA, card.id)["qa"]
    assert qa["sees"] is True and "can see screens" in qa["words"] and qa["can_hand"] is False


def test_a_model_nothing_vouches_for_counts_as_cant_see(qa_db):
    qa_db["builder"] = ("http://box:8080/v1/chat/completions", "text-box-7b")
    db = qa_db["db"]()
    b, card, goal = _built(db, autopilot="auto")
    out = _pulse(db, b)
    assert len(out["handed"]) == 1
    assert "Nothing says it can see" in S.card_view(db, ADA, card.id)["qa"]["words"]


def test_the_tester_is_the_first_model_that_can_see_and_is_listed(qa_db):
    db = qa_db["db"]()
    qa_db["unlisted"] = {SEER[1]}
    qa_db["fallbacks"] = [("http://o:11434/v1/chat/completions", "llama3.1:8b"),
                          ("http://o:11434/v1/chat/completions", "qwen2.5vl:7b")]
    qa_db["sees"].update({"llama3.1:8b": False})
    assert Q.vision_pick(db, ADMIN) == ("http://o:11434/v1/chat/completions", "qwen2.5vl:7b", "")


def test_with_no_model_that_can_see_it_says_where_to_set_one(qa_db):
    db = qa_db["db"]()
    qa_db["vision"] = None
    b, card, goal = _built(db)
    _pulse(db, b)
    got = Q.hand(db, ADA, card.id)
    db.commit()
    assert got["qa_card"] is None and "Settings → Vision" in got["why"]
    assert S.card_view(db, ADA, card.id)["sub_cards"] == []
    qa_db["vision_enabled"] = False
    assert "switched off" in Q.vision_pick(db, ADMIN)[2]


def test_a_person_hands_qa_on_from_an_off_board_once(qa_db):
    db = qa_db["db"]()
    b, card, goal = _built(db)
    got = Q.hand(db, ADA, card.id)      # checks the builder first when the pulse hasn't yet
    db.commit()
    assert got["qa_card"] is not None and got["model"] == SEER[1]
    with pytest.raises(BoardRefused, match="already testing"):
        Q.hand(db, ADA, card.id)
    with pytest.raises(BoardRefused, match="QA card already"):
        Q.hand(db, ADA, got["qa_card"].id)
    with pytest.raises(BoardRefused, match="Apollo hands QA"):
        Q.hand(db, CHAT, card.id)


def test_qa_waits_for_the_goal_to_be_done(qa_db):
    db = qa_db["db"]()
    b = S.create_board(db, ADA, name="Pantheon", key="PAN")
    db.commit()
    S.add_card(db, ADA, b.id, title="Not built yet")
    db.commit()
    with pytest.raises(BoardRefused, match="goal is done"):
        Q.hand(db, ADA, "PAN-1")
    assert S.card_view(db, ADA, "PAN-1")["qa"] is None


def test_the_hand_off_is_cut_from_its_heading_or_is_the_whole_report():
    assert Q.handoff_from("Did it.\n\n**QA hand-off**\nWhat changed: x") == "**QA hand-off**\nWhat changed: x"
    assert Q.handoff_from("# QA handoff\nrun it") == "# QA handoff\nrun it"
    assert Q.handoff_from("Did the work, run make dev.") == "Did the work, run make dev."
    assert len(Q.handoff_from("x" * 20000)) == Q.HANDOFF_MAX


def test_with_no_hand_off_the_cards_acceptance_is_what_to_check(qa_db):
    qa_db["report"] = "Done."
    db = qa_db["db"]()
    b, card, goal = _built(db)
    _pulse(db, b)
    doc = S.card_view(db, ADA, card.id)["qa"]["handoff"]
    assert doc.startswith("Done.") and "What to check (the card's acceptance):" in doc
    assert "- a press downloads notes.md" in doc


def test_the_route_hands_qa_on(qa_db, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.board_routes as board_routes
    db = qa_db["db"]()
    b, card, goal = _built(db)
    cid = card.id
    db.close()
    manager = signed_in(monkeypatch, tmp_path / "auth")
    app = as_person(FastAPI(), ADMIN, auth_manager=manager)
    app.include_router(board_routes.setup_board_routes())
    c = TestClient(app)
    got = c.post(f"/api/boards/cards/{cid}/qa").json()
    assert got["qa"]["qa_card"]["ref"] == "PAN-2" and got["qa"]["can_hand"] is False
    again = c.post(f"/api/boards/cards/{cid}/qa")
    assert again.status_code == 409


def test_the_drawer_shows_the_limits_the_hand_off_and_the_button():
    js = (ROOT / "static/js/boardsView.js").read_text()
    assert "function drawQA(c, can)" in js and "_sec('QA', drawQA(c, can))" in js
    assert "/qa`, {}, hand" in js and "'Hand QA to a model that can see'" in js
    assert "The builder\\'s hand-off" in js and "p.model" in js
    css = (ROOT / "static/cockpit.css").read_text()
    assert "html.cockpit .bd-qa-limits.is-blind" in css and "html.cockpit .bd-qa-doc" in css


def test_the_tester_is_told_what_unloads_first_when_the_machine_is_short(qa_db):
    """The owner, 2026-12-10: "Can it pass on that the current model may need
    to be unloaded for the next model to load?" The QA hand-off asks the
    shared loader about the tester's model and passes its sentence on: in the
    QA card's brief, the proposal's why, the hand-off event and the drawer."""
    db = qa_db["db"]()
    qa_db["swap"] = "qwen-coder unloads first so qwen-vl has room: the two don't fit in the 24 GB LM Studio may use."
    b, card, goal = _built(db)
    got = Q.hand(db, ADA, card.id)
    db.commit()
    assert qa_db["swap_asked"] == [(SEER[0], SEER[1])]
    qa = got["qa_card"]
    assert qa.body.endswith("Before the tester loads: " + qa_db["swap"])
    proposal = json.loads(qa.proposal) if isinstance(qa.proposal, str) else qa.proposal
    assert qa_db["swap"] in proposal["why"]
    assert S.card_view(db, ADA, card.id)["qa"]["room"] == qa_db["swap"]


def test_nothing_is_said_when_the_tester_fits_or_the_loader_fails(qa_db, monkeypatch):
    db = qa_db["db"]()
    b, card, goal = _built(db)
    got = Q.hand(db, ADA, card.id)
    db.commit()
    assert "Before the tester loads" not in got["qa_card"].body
    assert S.card_view(db, ADA, card.id)["qa"]["room"] == ""

    def broken(url, model, **kw):
        raise RuntimeError("server gone")
    monkeypatch.setattr("src.model_swap.plan", broken)
    assert Q.room_line("http://127.0.0.1:1234/v1", "qwen-vl") == ""


def test_the_drawer_shows_the_loaders_sentence():
    js = (ROOT / "static/js/boardsView.js").read_text()
    assert "if (q.room) box.appendChild(_el('p', 'bd-qa-room', q.room));" in js
    assert "html.cockpit .bd-qa-room" in (ROOT / "static/cockpit.css").read_text()
