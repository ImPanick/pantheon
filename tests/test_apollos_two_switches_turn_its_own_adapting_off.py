# SPDX-License-Identifier: AGPL-3.0-or-later
"""The person's two switches: Apollo's voice nudges, and "just do it".

The owner's brief (2026-11-25) left both open: "whether dials adapt visibly
from reactions with one-tap undo, and whether just do it is offered after
clean approvals for him to confirm" ("don't build either way without asking").
Both were already built and on. Asked, his answer (2026-11-26) was "Keep both,
add an off switch": both stay on by default, and each gets a per-person switch
in the pane.

Driven over a temp database: `src/apollo/adapts.py` (the switches),
`voice.py` and the frame (a nudge is refused and no longer asked for),
`trust.py` and the scheduler's park (no offer, and a granted kind is asked
about again), the routes, and the pane's two switch rows under node.
"""
import asyncio
import shutil
import sys
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from src.apollo import adapts, frame, trust as Tr, voice as V
from src.apollo.errors import ApolloRefused
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, MEMBER, as_person, signed_in
from tests.test_apollos_just_do_it_is_earned_per_kind_and_granted_by_the_person import _allow, _lead

ADA = "ada"
BOB = "bob"


@pytest.fixture
def db(apollo_db):
    d = apollo_db()
    yield d
    d.close()


# -- both are on until the person turns one off --------------------------------

def test_both_are_on_for_a_person_who_never_touched_them(db):
    assert adapts.read(db, ADA) == {"voice_nudges": True, "just_do_it": True}
    assert V.to_dict(db, ADA)["nudging"] is True and Tr.offering(db, ADA) is True
    # Reading them makes no row: nothing is written for a person until they choose.
    from core.database import ApolloAdapt
    assert db.query(ApolloAdapt).count() == 0


def test_a_switch_is_on_or_off_and_only_one_of_the_two(db):
    with pytest.raises(ApolloRefused):
        adapts.save(db, ADA, "voice_nudges", "off")
    with pytest.raises(ApolloRefused):
        adapts.save(db, ADA, "pushback", False)
    assert adapts.save(db, ADA, "voice_nudges", False) is True
    assert adapts.save(db, ADA, "voice_nudges", False) is False, "already off: nothing changed"
    assert adapts.read(db, ADA) == {"voice_nudges": False, "just_do_it": True}
    assert adapts.read(db, BOB) == {"voice_nudges": True, "just_do_it": True}, "one person's switch is theirs alone"


# -- voice nudges off -----------------------------------------------------------

def test_with_nudges_off_apollo_is_refused_and_no_longer_told_to_nudge(db):
    made = V.nudge(db, ADA, "warm", "They asked for a friendlier tone twice.")
    assert V.to_dict(db, ADA)["warmth"] == 1
    assert "nudge_voice" in frame.build_parts(db, ADA)[0]

    out = V.set_voice(db, ADA, nudging=False)
    assert out["nudging"] is False and out["warmth"] == 1, "turning the switch moves no dial"
    with pytest.raises(ApolloRefused) as err:
        V.nudge(db, ADA, "playful", "They joked back.")
    assert err.value.status == 409 and err.value.sentence == V.NUDGES_OFF
    assert V.to_dict(db, ADA)["play"] == 0
    head = frame.build_parts(db, ADA)[0]
    assert "nudge_voice" not in head, "told to nudge and then refused, a model apologises for a setting"
    assert "Push back." in head and V.PUSHBACK in head, "pushback is not a dial, and not behind this switch"
    assert "nudge_voice" in frame.build_parts(db, BOB)[0]

    # What Apollo already changed stays listed, and its Undo still works.
    assert [n["id"] for n in V.to_dict(db, ADA)["nudges"]] == [made["id"]]
    assert V.undo(db, ADA, made["id"])["warmth"] == 0
    # The person's own hand on the dials is not behind the switch.
    assert V.set_voice(db, ADA, play=2)["play"] == 2


def test_nudges_come_back_with_the_switch(db):
    V.set_voice(db, ADA, nudging=False)
    V.set_voice(db, ADA, nudging=True)
    assert V.nudge(db, ADA, "terse", "They keep cutting replies short.")["to"] == -1
    assert "nudge_voice" in frame.build_parts(db, ADA)[0]


def test_the_character_without_its_nudge_line_is_otherwise_the_same():
    on, off = frame.character(ADA), frame.character(ADA, nudging=False)
    assert frame.NUDGE_LINE.format(who=ADA) in on
    assert off == on.replace(frame.NUDGE_LINE.format(who=ADA), "")


# -- "just do it" off --------------------------------------------------------------

def test_with_just_do_it_off_clean_yeses_earn_no_offer_until_it_is_back_on(db):
    run = _lead(db, ADA)
    assert Tr.set_offering(db, ADA, False) == {"offering": False}
    assert _allow(db, run, times=6) is None
    (row,) = Tr.list_for(db, ADA)
    assert (row["state"], row["streak"]) == ("drafting", 6), "the record is still kept"
    assert row["words"] == "Apollo asks before send_email for mail reply."
    Tr.set_offering(db, ADA, True)
    offer = _allow(db, run)
    assert offer["state"] == "offered" and offer["streak"] == 7


def test_turning_it_off_withdraws_an_open_offer_and_yes_to_it_is_refused(db):
    run = _lead(db, ADA)
    offer = _allow(db, run, times=5)
    assert offer["state"] == "offered"
    Tr.set_offering(db, ADA, False)
    (row,) = Tr.list_for(db, ADA)
    assert (row["state"], row["streak"]) == ("drafting", 5)
    assert Tr.list_for(db, ADA, state="offered") == [], "nothing is left under Needs you or for a check-in to say"
    with pytest.raises(ApolloRefused) as err:
        Tr.answer(db, ADA, offer["id"], True, may_auto=True)
    assert err.value.status == 409


def test_a_granted_kind_is_asked_about_again_while_it_is_off_and_kept_for_when_it_is_on(apollo_db, monkeypatch):
    from core.database import ScheduledTask
    from src.task_scheduler import TaskScheduler
    db = apollo_db()
    run = _lead(db, ADA)
    offer = _allow(db, run, times=5)
    Tr.answer(db, ADA, offer["id"], True, may_auto=True)
    db.commit()
    task = db.query(ScheduledTask).filter(ScheduledTask.id == run).first()
    sched = TaskScheduler(None)
    answered = []

    async def answer_question(**kw):
        answered.append(kw["approval_id"])
        return "resumed", None
    monkeypatch.setattr(sched, "answer_question", answer_question)
    monkeypatch.setattr("src.approval_mode.may_use_auto", lambda owner, **k: True)

    async def park(n):
        card = {"action": {"tool": "send_email", "content": "{}", "effects": ["send_message"]}}
        did = sched._apollo_just_does_it(db, task, f"r{n}", {"approval_id": f"ap-{n}", "session_id": "s", "card": card},
                                         "send_email")
        await asyncio.sleep(0.05)
        return did

    assert asyncio.run(park(1)) is True
    Tr.set_offering(db, ADA, False)
    db.commit()
    assert Tr.granted_kind(db, ADA, run, "send_email") is None
    assert asyncio.run(park(2)) is False, "off: the card goes to the person"
    (row,) = Tr.list_for(db, ADA)
    assert row["state"] == "granted", "the grant is kept, not thrown away by the switch"
    assert row["words"] == "Apollo asks before send_email for mail reply while this is off."
    Tr.set_offering(db, ADA, True)
    db.commit()
    assert asyncio.run(park(3)) is True
    assert answered == ["ap-1", "ap-3"]
    db.close()


def test_one_persons_switch_never_reaches_anothers(db):
    Tr.set_offering(db, ADA, False)
    V.set_voice(db, ADA, nudging=False)
    run = _lead(db, BOB, n=9)
    out = None
    for _ in range(5):
        out = Tr.record(db, BOB, run, "approve_task", "send_email") or out
    assert out["state"] == "offered"
    assert V.nudge(db, BOB, "warm", "They asked for warmth.")["to"] == 1


# -- the routes ------------------------------------------------------------------

@pytest.fixture
def as_who(apollo_db, tmp_path, monkeypatch):
    manager = signed_in(monkeypatch, tmp_path / "auth")
    import routes.apollo_routes as apollo_routes

    def client(who):
        app = as_person(FastAPI(), who, auth_manager=manager)
        app.include_router(apollo_routes.setup_apollo_routes())
        return TestClient(app)
    return client


def test_each_person_turns_their_own_switches_through_the_routes(apollo_db, as_who):
    ada, bob = as_who(ADMIN), as_who(MEMBER)
    assert ada.get("/api/apollo/voice").json()["nudging"] is True
    seen = ada.get("/api/apollo/trust").json()
    assert seen["offering"] is True and seen["offer_after"] == Tr.OFFER_AFTER == 5

    assert ada.put("/api/apollo/voice", json={"nudging": False}).json()["nudging"] is False
    assert ada.put("/api/apollo/trust", json={"offering": False}).json() == {"offering": False}
    assert ada.get("/api/apollo/voice").json()["nudging"] is False
    assert ada.get("/api/apollo/trust").json()["offering"] is False
    assert bob.get("/api/apollo/voice").json()["nudging"] is True
    assert bob.get("/api/apollo/trust").json()["offering"] is True

    assert ada.put("/api/apollo/trust", json={"offering": "sometimes"}).status_code == 422
    assert ada.put("/api/apollo/trust", json={}).status_code == 422
    assert ada.put("/api/apollo/voice", json={"nudging": True, "warmth": 1}).json()["nudging"] is True


def test_only_the_person_turns_a_switch_on_or_says_yes_and_anyone_of_theirs_turns_one_off(apollo_db, as_who, monkeypatch):
    """Apollo is the assistant, and the assistant reaches every route of its
    person's through its own loopback (`app_api`, which arrives named as them).
    So it could turn its own nudges back on, turn "just do it" back on, and
    answer yes to its own offer. What widens what Apollo does without asking
    is the person's alone; what narrows it stays open."""
    from core.middleware import INTERNAL_TOOL_HEADER
    import src.approval_mode as approval_mode
    monkeypatch.setattr(approval_mode, "may_use_auto", lambda owner, **k: True)
    ada = as_who(ADMIN)
    loopback = {INTERNAL_TOOL_HEADER: "the assistant's own"}
    db = apollo_db()
    offer = _allow(db, _lead(db, ADA), times=5)
    assert offer["state"] == "offered"
    db.commit()
    db.close()

    # Narrowing: allowed from the loopback too.
    assert ada.put("/api/apollo/voice", json={"nudging": False}, headers=loopback).json()["nudging"] is False
    assert ada.put("/api/apollo/voice", json={"warmth": 1}, headers=loopback).status_code == 200, "a dial is not a switch"
    # Widening: refused, in words, and nothing changed.
    for call in (lambda: ada.put("/api/apollo/voice", json={"nudging": True}, headers=loopback),
                 lambda: ada.put("/api/apollo/trust", json={"offering": True}, headers=loopback),
                 lambda: ada.post(f"/api/apollo/trust/{offer['id']}", json={"answer": "yes"}, headers=loopback)):
        refused = call()
        assert refused.status_code == 403, refused.text
        assert refused.json()["detail"] == "Only you can turn that on, from the Apollo pane."
    assert ada.get("/api/apollo/voice").json()["nudging"] is False
    assert [r["state"] for r in ada.get("/api/apollo/trust").json()["trust"]] == ["offered"]

    # The person, from the pane: yes grants it, and the switches turn back on.
    assert ada.post(f"/api/apollo/trust/{offer['id']}", json={"answer": "yes"}).json()["state"] == "granted"
    assert ada.put("/api/apollo/voice", json={"nudging": True}).json()["nudging"] is True
    # Off, and a no to an offer, stay open to the loopback.
    assert ada.put("/api/apollo/trust", json={"offering": False}, headers=loopback).json() == {"offering": False}
    assert ada.put("/api/apollo/trust", json={"offering": True}).json() == {"offering": True}


# -- the pane's two switch rows --------------------------------------------------

sys.path.insert(0, str(Path(__file__).resolve().parent))


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_pane_draws_both_switches_and_each_sends_its_own_write(tmp_path):
    from test_tool_effect_surfaces_js import _make_sandbox, _run
    from test_apollos_pane_shows_the_work_and_what_it_knows_js import PANE, _PREAMBLE, _SHIM, _STUBS
    box = _make_sandbox(tmp_path, PANE, _SHIM, _STUBS)
    o = _run(box, _PREAMBLE, """
        const voice = { warmth: 0, play: 0, preset: 'apollo', presets: [], nudges: [], nudging: true, pushback: 'p' };
        const trust = { trust: [{ id: 't1', kind: 'mail reply', tool: 'send_email', state: 'granted',
                                  words: 'Apollo just does send_email for mail reply.' }], offering: true, offer_after: 5 };
        routes['GET /api/apollo/tasks'] = () => [200, { tasks: [] }];
        routes['GET /api/apollo/voice'] = () => [200, voice];
        routes['GET /api/apollo/trust'] = () => [200, trust];
        routes['PUT /api/apollo/voice'] = (m, u, b) => { voice.nudging = b.nudging; return [200, voice]; };
        routes['PUT /api/apollo/trust'] = (m, u, b) => { trust.offering = b.offering; return [200, { offering: b.offering }]; };
        P.openApolloPane();
        await settle();
        const rows = () => all(pane(), 'apo-switch').map((r) => ({ t: text(all(r, 'apo-switch-t')[0]), h: text(all(r, 'apo-switch-h')[0]),
          box: r._walk([]).find((n) => n.tagName === 'INPUT') }));
        const find = (t) => rows().find((r) => r.t === t);
        const before = rows().filter((r) => /Apollo|just do it/.test(r.t)).map((r) => [r.t, r.box.checked]);
        const hint = find('Offer to just do it').h;
        const flip = async (t) => { const r = find(t); r.box.checked = !r.box.checked; r.box.dispatchEvent({ type: 'change' }); await settle(); };
        await flip('Let Apollo adjust its voice');
        await flip('Offer to just do it');
        const after = rows().filter((r) => /Apollo|just do it/.test(r.t)).map((r) => [r.t, r.box.checked]);
        const sections = all(pane(), 'apo-sec-t').map(text);
        out({ before, after, hint, sections, writes: sent.filter((s) => s.method !== 'GET').map((s) => [s.method, s.url, s.body]),
              toasts, kept: all(pane(), 'apo-nudge-t').map(text) });
        P.closeApolloPane();
    """)
    assert o["before"] == [["Let Apollo adjust its voice", True], ["Offer to just do it", True]]
    assert o["after"] == [["Let Apollo adjust its voice", False], ["Offer to just do it", False]]
    assert o["hint"].startswith("After 5 clean yeses in a row for one kind of work")
    assert o["writes"] == [["PUT", "/api/apollo/voice", {"nudging": False}],
                           ["PUT", "/api/apollo/trust", {"offering": False}]]
    assert "Off. Apollo leaves its voice where you set it." in o["toasts"]
    assert "Off. Apollo asks every time." in o["toasts"]
    assert "Apollo just does" in o["sections"] and "Voice" in o["sections"]
    assert o["kept"] == ["Apollo just does send_email for mail reply."], "a grant stays listed with its Ask me again"
