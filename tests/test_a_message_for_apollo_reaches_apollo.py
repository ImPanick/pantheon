# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B3010`: what a person types to an agent, meant for Apollo, reaches Apollo.

The owner, 2026-12-26: *"if the user talks to an agent but is clearly meaning
to talk to apollo, the agent should pass that chat back to apollo..."*

The real app, booted as it is run, over HTTP (`tests/helpers/passed_on.py`);
only the model is a stand-in. Each test is what a person does and what each of
the two chats then holds.
"""
from __future__ import annotations

import time

import pytest

from tests.helpers.passed_on import App, note, said

WATCH = {"agent": "topic-watcher"}
STORY = " ".join(f"part{i}" for i in range(60))


@pytest.fixture(scope="module")
def app(tmp_path_factory):
    a = App(tmp_path_factory.mktemp("passed-on"))
    try:
        yield a.boot().sign_in()
    finally:
        a.stop()


@pytest.fixture(autouse=True)
def script(app):
    m = app.model
    m.reads = {}
    m.slow = {}
    m.look_delay = 0.0
    m.says = [("partner in Pantheon", "On it."), ("Topic Watcher", "Watcher here.")]
    m.asked.clear()
    app.quiet(app.apollo)
    yield


def test_a_clear_message_goes_to_apollo_in_the_persons_own_words(app):
    app.model.reads = {"kitchen quote": ("APOLLO", "NO")}
    chat = app.chat()
    app.say(chat, "what is new on solar?", **WATCH)
    before = len(app.lines(app.apollo))
    evs = app.say(chat, "Apollo, start a goal for the kitchen quote", **WATCH)
    n = note(evs)
    assert n["state"] == "with_apollo" and n["side"] == "agent" and n["session"] == app.apollo
    assert said(evs).startswith("That one is for Apollo, so I've passed it on.")
    got = app.until(lambda: (lines := app.lines(app.apollo)[before:]) and len(lines) == 2 and lines)
    assert got == [("user", "Apollo, start a goal for the kitchen quote"), ("assistant", "On it. ")]
    # The agent never saw it, Apollo knows where it came from, once.
    assert not [t for t in app.model.turns("kitchen quote") if "summoned Topic Watcher" in t]
    [turn] = [t for t in app.model.turns("kitchen quote") if "partner in Pantheon" in t]
    assert "They typed their newest message in Topic Watcher's chat, not here." in turn
    assert "- what is new on solar?" in turn and f"is chat {chat}" in turn
    # Both chats keep the note, so a reload says it.
    [mine] = app.history(chat)[-1]["metadata"]["agent_notes"]
    [theirs] = app.history(app.apollo)[-1]["metadata"]["agent_notes"]
    assert (mine["id"], mine["side"]) == (n["id"], "agent") and (theirs["id"], theirs["side"]) == (n["id"], "apollo")


def test_an_ordinary_message_costs_no_look_and_changes_nothing(app):
    chat = app.chat()
    evs = app.say(chat, "make the summary shorter", **WATCH)
    assert note(evs) is None and said(evs) == "Watcher here. "
    assert app.model.looks() == []
    evs = app.say(chat, "Skip anything about Apollo missions", **WATCH)
    assert note(evs) is None and said(evs) == "Watcher here. " and len(app.model.looks()) == 1


def test_a_chat_with_no_agent_is_left_alone(app):
    app.model.reads = {"kitchen": ("APOLLO", "NO")}
    evs = app.say(app.chat(), "Apollo, start a goal for the kitchen")
    assert note(evs) is None and app.model.looks() == []


def test_apollos_own_chat_is_not_looked_at(app):
    app.model.reads = {"kitchen": ("APOLLO", "NO")}
    evs = app.say(app.apollo, "Apollo, start a goal for the kitchen")
    assert note(evs) is None and app.model.looks() == [] and said(evs) == "On it. "


def test_a_message_for_both_is_split_and_each_is_told(app):
    app.model.reads = {"the roof": ("BOTH", "PART")}
    chat = app.chat()
    evs = app.say(chat, "Watch solar too, and have another agent look at the roof", **WATCH)
    assert note(evs)["part"] == "part" and said(evs) == "Watcher here. "
    [agent] = [t for t in app.model.turns("the roof") if "summoned Topic Watcher" in t]
    assert "Do your own part of it." in agent
    app.quiet(app.apollo)
    [apollo] = [t for t in app.model.turns("the roof") if "partner in Pantheon" in t]
    assert "Do only the part that is for you" in apollo


def test_an_unclear_message_stays_and_one_press_passes_it_on(app):
    app.model.reads = {"the website": ("APOLLO", "YES")}
    chat = app.chat()
    before = len(app.lines(app.apollo))
    evs = app.say(chat, "Can someone do the website at some point?", **WATCH)
    n = note(evs)
    assert n["state"] == "offered" and said(evs) == "Watcher here. "
    time.sleep(0.5)
    assert len(app.lines(app.apollo)) == before, "nothing went anywhere"
    out = app.press(n["id"], "pass")
    assert out["state"] == "with_apollo"
    got = app.until(lambda: (x := app.lines(app.apollo)[before:]) and len(x) == 2 and x)
    assert got[0] == ("user", "Can someone do the website at some point?")
    assert "Don't do again what Topic Watcher did" in app.model.turns("the website")[-1]
    assert app.press(n["id"], "pass")["state"] == "with_apollo"
    time.sleep(0.5)
    assert len(app.lines(app.apollo)) == before + 2, "a second press sends nothing"


def test_taking_it_back_stops_apollo_and_gives_the_agent_the_words(app):
    app.model.reads = {"garden plan": ("APOLLO", "NO")}
    app.model.says.insert(0, ("partner in Pantheon", STORY))
    app.model.slow = {"partner in Pantheon": 0.2}
    chat = app.chat()
    n = note(app.say(chat, "Start on the garden plan", **WATCH))
    app.until(lambda: app.http.get(f"/api/chat/stream_status/{app.apollo}").json().get("status") == "streaming")
    time.sleep(0.8)
    out = app.press(n["id"], "back")
    assert (out["state"], out["back"]) == ("taken_back", "started")
    got = app.until(lambda: (x := app.lines(chat)) and len(x) == 4 and x)
    assert got[-2:] == [("user", "Start on the garden plan"), ("assistant", "Watcher here. ")]
    theirs = app.lines(app.apollo)
    assert theirs[-1] == ("assistant", "You took that one back: it was for Topic Watcher. I've dropped it.")
    assert "part59" not in theirs[-2][1], "Apollo stopped where it was"
    # The person said whose it is: the same words aren't sent away again.
    app.model.asked.clear()
    assert note(app.say(chat, "Start on the garden plan", **WATCH)) is None and app.model.looks() == []


def test_apollo_busy_takes_it_next_and_is_not_cut_off(app):
    app.model.reads = {"attic": ("APOLLO", "NO")}
    app.model.says.insert(0, ("a long story", STORY))
    app.model.slow = {"a long story": 0.12}
    before = len(app.lines(app.apollo))
    talking, _ = app.saying(app.apollo, "tell me a long story")
    app.until(lambda: app.model.turns("a long story"))
    chat = app.chat()
    # On a local model the look itself waits its turn; calling Apollo by name
    # is plain enough without one.
    evs = app.say(chat, "Apollo, clear the attic goal", **WATCH)
    n = note(evs)
    assert n["state"] in ("waiting", "with_apollo")
    talking.join(30)
    app.until(lambda: app.state(n["id"])["state"] == "with_apollo", 40)
    got = app.until(lambda: (x := app.lines(app.apollo)[before:]) and len(x) == 4 and x)
    assert "part59" in got[1][1], "the answer it was giving is whole"
    assert got[2] == ("user", "Apollo, clear the attic goal")


def test_a_word_to_a_working_agent_goes_to_apollo_and_not_into_its_run(app):
    app.model.reads = {"paint job": ("APOLLO", "NO")}
    app.model.says.insert(0, ("a solar tale", STORY))
    app.model.slow = {"a solar tale": 0.2}
    chat = app.chat()
    working, _ = app.saying(chat, "a solar tale", **WATCH)
    app.until(lambda: app.model.turns("a solar tale"))
    out = app.http.post(f"/api/chat/steer/{chat}", json={"text": "Apollo, start the paint job"}).json()
    assert out["accepted"] is True and out["pending"] == 0
    assert out["handed"]["gone"] is True and out["handed"]["agent"] == "Topic Watcher"
    plain = app.http.post(f"/api/chat/steer/{chat}", json={"text": "shorter words"}).json()
    assert plain["accepted"] is True and "handed" not in plain
    working.join(40)
    pid = out["handed"]["id"]
    app.until(lambda: app.state(pid)["state"] == "with_apollo", 40)
    kept = app.lines(chat)
    assert ("user", "Apollo, start the paint job") in kept
    # Apollo is told of the tale, as what the person said before.
    assert not [t for t in app.model.turns("Apollo, start the paint job") if "summoned Topic Watcher" in t]
    assert [t for t in app.model.turns("a solar tale") if "summoned Topic Watcher" in t]


def test_a_word_typed_while_it_is_asked_whom_the_first_was_for_is_not_lost(app):
    app.model.reads = {"paint job": ("APOLLO", "NO")}
    app.model.look_delay = 1.2
    chat = app.chat()
    working, evs = app.saying(chat, "Apollo, start the paint job", **WATCH)
    app.until(lambda: app.model.looks())
    r = app.http.post(f"/api/chat/steer/{chat}", json={"text": "in blue"})
    assert r.status_code == 409 and r.json()["reason"] == "no_active_run", "the page keeps it and sends it next"
    working.join(20)
    assert note(evs)["state"] == "with_apollo"


def test_an_answer_for_both_answers_the_lead_and_says_what_to_leave(app):
    app.model.reads = {"the roof": ("BOTH", "PART")}
    tid = _goal(app, "Plan the attic", state="needs_you", question="Which week?")
    r = app.http.post(f"/api/apollo/tasks/{tid}/answer",
                      json={"answer": "The first one, and have another agent do the roof"}).json()
    assert r["handed"]["part"] == "part" and r["handed"]["gone"] is False and r["state"] == "working"
    # The lead hears it beside the answer, which stays the person's alone.
    [ran, *_] = app.until(lambda: app.model.turns("Do the goal Apollo handed you"))
    assert "I answered: The first one, and have another agent do the roof" in ran
    assert "Leave the rest alone" in ran


def test_only_the_person_moves_their_words(app):
    app.model.reads = {"cellar": ("APOLLO", "YES")}
    n = note(app.say(app.chat(), "Someone should do the cellar", **WATCH))
    import httpx
    stranger = httpx.Client(base_url=app.url)
    assert stranger.post(f"/api/apollo/passbacks/{n['id']}/pass").status_code == 401
    app.http.post("/api/auth/users", json={"username": "bob", "password": "another-long-pass"})
    stranger.post("/api/auth/login", json={"username": "bob", "password": "another-long-pass", "remember": True})
    assert stranger.post(f"/api/apollo/passbacks/{n['id']}/pass").status_code == 404
    assert stranger.get("/api/apollo/passbacks", params={"ids": n["id"]}).json() == {"passbacks": []}
    assert app.state(n["id"])["state"] == "offered"


def test_a_nobody_chat_passes_nothing_on(app):
    app.model.reads = {"kitchen": ("APOLLO", "NO")}
    evs = app.say(app.chat(), "Apollo, start a goal for the kitchen", incognito="true", **WATCH)
    assert note(evs) is None and app.model.looks() == []


def test_a_message_the_page_wrote_is_the_agents(app):
    app.model.reads = {"kitchen": ("APOLLO", "NO")}
    evs = app.say(app.chat(), "Apollo, start a goal for the kitchen", by_page="true", **WATCH)
    assert note(evs) is None and app.model.looks() == []


def test_an_api_token_passes_nothing_on(app):
    app.model.reads = {"kitchen": ("APOLLO", "NO")}
    r = app.http.post("/api/tokens", data={"name": "t", "scopes": "chat"}, json=None)
    if r.status_code != 200:
        r = app.http.post("/api/tokens", json={"name": "t", "scopes": ["chat"]})
    assert r.status_code == 200, r.text
    token = r.json().get("token") or r.json().get("raw_token")
    import httpx
    r = httpx.post(f"{app.url}/api/chat_stream", headers={"Authorization": f"Bearer {token}"}, timeout=60, data={
        "message": "Apollo, start a goal for the kitchen", "session": app.chat(), "mode": "agent", **WATCH})
    assert "apollo_passback" not in r.text and app.model.looks() == []


# ── goals: a lead's question, its chat, and what Apollo starts ──────────────

def _goal(app, title, **cols):
    r = app.http.post("/api/apollo/tasks", json={"title": title, "start": False})
    assert r.status_code == 200, r.text
    tid = r.json()["id"]
    if cols:
        app.sql(f"UPDATE apollo_tasks SET {', '.join(f'{k} = ?' for k in cols)} WHERE id = ?", *cols.values(), tid)
    return tid


def test_words_for_apollo_in_a_leads_answer_box_leave_the_question_open(app):
    app.model.reads = {"the taxes": ("APOLLO", "NO")}
    lead_chat = app.chat("the lead's")
    tid = _goal(app, "Plan the trip", state="needs_you", question="Which week?", session_id=lead_chat)
    before = len(app.lines(app.apollo))
    r = app.http.post(f"/api/apollo/tasks/{tid}/answer", json={"answer": "Put someone on the taxes"}).json()
    assert r["handed"]["gone"] is True and r["started"] is False
    assert (r["state"], r["question"]) == ("needs_you", "Which week?")
    got = app.until(lambda: (x := app.lines(app.apollo)[before:]) and len(x) == 2 and x)
    assert got[0] == ("user", "Put someone on the taxes")
    assert "works on the goal “Plan the trip” (needs_you" in app.model.turns("the taxes")[-1]
    assert app.lines(lead_chat)[0] == ("user", "Put someone on the taxes"), "the lead's chat says where it went"
    # Taken back, it is the answer it was typed as.
    out = app.press(r["handed"]["id"], "back")
    assert (out["state"], out["back"]) == ("taken_back", "answered")
    assert app.http.get(f"/api/apollo/tasks/{tid}").json()["state"] == "working"


def test_an_answer_and_an_edited_fix_go_to_the_lead(app):
    tid = _goal(app, "Pick the paint", state="needs_you", question="Which color?")
    r = app.http.post(f"/api/apollo/tasks/{tid}/answer", json={"answer": "the blue one"}).json()
    assert "handed" not in r and r["state"] == "working" and app.model.looks() == []
    app.model.reads = {"nginx": ("APOLLO", "NO")}
    tid = _goal(app, "Fix the host", state="needs_you", question="Run it?")
    r = app.http.post(f"/api/apollo/tasks/{tid}/answer", json={"answer": "stop nginx", "for_lead": True}).json()
    assert "handed" not in r and app.model.looks() == []


def test_a_board_cards_answer_box_is_looked_at_too(app):
    app.model.reads = {"the taxes": ("APOLLO", "NO")}
    board = app.http.post("/api/boards", json={"name": "Home"}).json()
    bid = board.get("id") or board["board"]["id"]
    card = app.http.post(f"/api/boards/{bid}/cards", json={"title": "Paint"}).json()
    cid = card.get("id") or card["card"]["id"]
    tid = _goal(app, "Paint the hall", state="needs_you", question="Which color?")
    app.sql("UPDATE board_cards SET goal_id = ? WHERE id = ?", tid, cid)
    r = app.http.post(f"/api/boards/cards/{cid}/answer", json={"answer": "Put someone on the taxes"})
    assert r.status_code == 200, r.text
    assert r.json()["handed"]["gone"] is True and r.json()["started"] is False
    assert app.http.get(f"/api/apollo/tasks/{tid}").json()["state"] == "needs_you"


def test_a_sealed_spaces_words_stay_in_its_own_apollo(app):
    app.model.reads = {"the taxes": ("APOLLO", "NO")}
    sp = app.http.post("/api/apollo/spaces", json={"name": "Sealed", "airgapped": True}).json()
    lead_chat = app.chat("sealed lead")
    _goal(app, "Quiet work", state="working", session_id=lead_chat, space_id=sp["id"])
    before = app.lines(app.apollo)
    n = note(app.say(lead_chat, "Put someone on the taxes"))
    assert n["state"] == "with_apollo", n
    assert n["session"] not in (app.apollo, lead_chat)
    app.until(lambda: len(app.lines(n["session"])) == 2)
    assert app.lines(app.apollo) == before, "nothing of it reached the Apollo outside"


def test_taking_it_back_stops_the_goal_apollo_started_for_it(app):
    app.model.reads = {"the attic": ("APOLLO", "NO")}
    call = "```apollo\n" + '{"action": "create_task", "title": "Clear the attic"}' + "\n```"
    app.model.says = [("Clear the attic", "Started."), ("partner in Pantheon", call), ("Topic Watcher", "Watcher here.")]
    n = note(app.say(app.chat(), "Get someone to clear out the attic", **WATCH))
    app.until(lambda: app.state(n["id"])["goals"] == 1, 40)
    app.quiet(app.apollo)
    out = app.press(n["id"], "back")
    assert out["stopped"] == ["Clear the attic"]
    [goal] = [t for t in app.http.get("/api/apollo/tasks").json()["tasks"] if t["title"] == "Clear the attic"]
    assert goal["state"] == "needs_you", "stopped, as its own Stop leaves it"
    assert goal["question"] == "You stopped it. Run it again?"
    acknowledgement = app.lines(app.apollo)[-1]
    assert acknowledgement[1].endswith("stopped what I had started for it: “Clear the attic”.")
    assert app.press(n["id"], "back")["state"] == "taken_back"
    lines = app.lines(app.apollo)
    assert lines[-1] == acknowledgement and lines.count(acknowledgement) == 1
