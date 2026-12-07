# SPDX-License-Identifier: AGPL-3.0-or-later
"""A goal working in a Code project is one the Code window can talk to.

The Code IDE audit (2026-12-06) left three gaps where an Apollo goal meets
the Code window, all in Apollo's own files:
  * Apollo opened a goal's project without the goal, so the window didn't
    show which goal works there;
  * a Deny of a goal lead's change went to the Code chat in front, not to the
    lead whose run wrote it;
  * the Code chat's Undo put back files a goal lead wrote at the same time.

Checked here, with the real `code_project.py`, `code_children.bind_goal`,
`code_checkpoints.split_kept`, `tasks.create` and `fleet.hand_off`:
  * a project's goal chats are the bound goal's and its teammates', and no
    other project's;
  * a Deny of a working lead's change reaches that lead at its next step,
    whole or cut to what a step takes; a lead that isn't running gets
    nothing, and the window hands it to its own chat as before;
  * an Undo in the Code chat keeps what a goal lead wrote since, and the
    chat's own files still go back;
  * the Apollo page opens the project with its goal, and the window sends a
    Deny to the chat only when the lead didn't take it.
"""
from __future__ import annotations

import pathlib

import pytest

from src import code_checkpoints as CK
from src import code_children as CC
from src.apollo import code_project as CP
from src.apollo import fleet as F
from src.apollo import runs
from src.apollo import tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)

ADA = "ada"
SITE = "/home/ada/projects/keystone-inc-website"
ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture
def db(apollo_db):
    d = apollo_db()
    yield d
    d.close()


@pytest.fixture
def goal(db, monkeypatch):
    monkeypatch.setattr("src.apollo.lead.pick_lead", lambda owner, text, **k: None)
    g = T.create(db, ADA, title="Design and build the Keystone Inc website", started_by="person")
    db.commit()
    CC.bind_goal(db, ADA, g.id, SITE)
    g.session_id = "lead-chat"
    db.commit()
    return g


def test_a_projects_goal_chats_are_its_goal_and_teammates(db, goal):
    runs.prepare(db, ADA, goal)
    mate = F.hand_off(db, ADA, goal, from_agent=goal.lead_agent, to_agent=None, brief="Write the CSS.",
                      lead={"name": "Stylist", "role": "Styles.", "tools": ["read_file", "write_file"]})
    mate.session_id = "mate-chat"
    other = T.create(db, ADA, title="Build the shop's API", started_by="person")
    db.commit()
    CC.bind_goal(db, ADA, other.id, "/home/ada/projects/shop")
    other.session_id = "shop-chat"
    db.commit()
    chats = CP.goal_chats(db, ADA, SITE)
    assert set(chats) == {"lead-chat", "mate-chat"}
    assert chats["mate-chat"].id == mate.id
    assert CP.goal_chats(db, "bob", SITE) == {}


def test_a_deny_reaches_the_working_lead_at_its_next_step(monkeypatch):
    import src.agent_loop as L
    import src.agent_runs as R
    sent = []
    monkeypatch.setattr(R, "is_steerable", lambda sid: sid == "lead-chat")
    monkeypatch.setattr(L, "submit_steer", lambda sid, text: sent.append((sid, text)) or {"accepted": True})
    msg = "Keystone lead: I denied your change in index.html, line 4. What's wrong with it: wrong logo"
    got = CP.deny_to_lead("lead-chat", msg, "Keystone lead")
    assert got == {"to": "Keystone lead", "accepted": True} and sent == [("lead-chat", msg)]
    assert CP.deny_to_lead("idle-chat", msg, "Keystone lead") is None, "a lead not running gets nothing"
    long = "Head line.\n\n" + "x" * 9000 + "\n\nRevise those lines in place."
    CP.deny_to_lead("lead-chat", long, "Keystone lead")
    cut = sent[-1][1]
    assert len(cut) <= L.STEER_MAX_CHARS and cut.startswith("Head line.") and cut.endswith("Revise those lines in place.")


def test_a_refused_steer_says_so(monkeypatch):
    import src.agent_loop as L
    import src.agent_runs as R
    monkeypatch.setattr(R, "is_steerable", lambda sid: True)
    monkeypatch.setattr(L, "submit_steer", lambda sid, text: {"accepted": False, "reason": "too_many"})
    assert CP.deny_to_lead("lead-chat", "x", "Keystone lead") == {"to": "Keystone lead", "accepted": False}


def test_an_undo_in_the_code_chat_keeps_what_a_goal_wrote(db, goal):
    keep = CP.keep_for_undo(db, ADA, SITE, "code-chat", ["other-lane"])
    assert keep == ["other-lane", "lead-chat"]
    assert CP.keep_for_undo(db, ADA, SITE, "lead-chat", None) == [], "a goal's own undo is its own"
    assert CP.keep_for_undo(db, ADA, "/home/ada/projects/shop", "code-chat", None) == []
    who = {"index.html": [{"session": "lead-chat"}], "app.js": [{"session": "code-chat"}],
           "style.css": [{"session": "lead-chat"}, {"session": "code-chat"}]}
    split = CK.split_kept(["index.html", "app.js", "style.css"], who, keep)
    assert split == {"restore": ["app.js"], "kept": ["index.html"], "shared": ["style.css"]}


def test_the_window_and_the_page_use_it():
    deck = (ROOT / "static/js/apolloDeck.js").read_text()
    assert "code.project({ path: p.path, goal: task.id })" in deck
    win = (ROOT / "static/js/codeWindow.js").read_text()
    assert "if (got.delivered)" in win and "if (res.delivered)" in win, "both Deny boxes check whether the lead took it"
    routes = (ROOT / "routes/code_routes.py").read_text()
    assert "CP.deny_to_lead(" in routes and "CP.keep_for_undo(" in routes
