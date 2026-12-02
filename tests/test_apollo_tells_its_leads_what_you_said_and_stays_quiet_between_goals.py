# SPDX-License-Identifier: AGPL-3.0-or-later
"""What reaches a goal's lead, and what reaches Apollo's chat.

Found by the wiring audit (`docs/apollo-audit.md`, 2026-11-25), each a thing
the framework had and one hop dropped:

  * a rule the person stated reached Apollo's own chat and never the agent
    doing the work; what they answered was written over before the lead read
    it; a reviewer was handed the brief and never the work it was to check;
  * a line about a goal in a space landed in Apollo's main chat, whatever the
    space; a goal started from the form said nothing in the chat at all;
  * a check-in that had nothing to say wrote "Apollo's check-in." and its run
    line into the chat on every tick, quiet hours included;
  * in Apollo's own chat, a goal worded like a web lookup had `apollo` taken
    away, so it could never become a task.
"""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from src.apollo import chat as C
from src.apollo import fleet as F
from src.apollo import progress as P
from src.apollo import rhythm as R
from src.apollo import runs
from src.apollo import spaces as S
from src.apollo import tasks as T
from tests.helpers.apollo_db import apollo_db  # noqa: F401  (fixture)
from tests.helpers.signed_in import ADMIN, as_person, signed_in

ADA = "ada"
REPO = Path(__file__).resolve().parents[1]
LEAD = SimpleNamespace(id="ops", name="Ops", memory="none", runbook="Check, then act.", tools=["bash"],
                       effects={})


def _apollo_chat(db, owner=ADA, name="Apollo", sid="s-apollo"):
    from core.database import CrewMember, Session as DbSession
    db.add(DbSession(id=sid, name=name, endpoint_url="http://localhost:11434", model="m", owner=owner))
    db.add(CrewMember(id=f"crew-{owner}", owner=owner, name=name, session_id=sid,
                      is_default_assistant=True, timezone="UTC"))
    db.commit()
    return sid


@pytest.fixture
def db(apollo_db, monkeypatch):
    import src.agents.catalogue as catalogue
    import src.agents.hires as hires
    roster = {"ops": LEAD,
              "writer": SimpleNamespace(id="writer", name="Writer", memory="none", runbook="Write it.",
                                        tools=["bash"], effects={}),
              "checker": SimpleNamespace(id="checker", name="Checker", memory="none",
                                         runbook="Check it.", tools=[], effects={})}
    monkeypatch.setattr(catalogue, "get_agent", lambda owner, agent_id: roster.get(str(agent_id or "")))
    monkeypatch.setattr(hires, "held_effects", lambda m, grants=None: dict(m.effects))
    monkeypatch.setattr(hires, "kit", lambda m, never: [t for t in m.tools if t not in never])
    d = apollo_db()
    _apollo_chat(d)
    yield d
    d.close()


def _goal(db, title="Book the venue", **kw):
    t = T.create(db, ADA, title=title, pick=lambda o, x: {"id": "ops"}, **kw)
    t.hire_id = f"hire-{t.id[:6]}"
    db.commit()
    return t


def _parts(db, t, manifest=LEAD):
    return runs.apollo_plan_parts(db, SimpleNamespace(id=t.hire_id, owner=ADA), manifest)


class _Chats:
    def __init__(self):
        self.lines = []

    def add_message(self, session_id, message):
        self.lines.append((session_id, message.content, dict(message.metadata or {})))


# ── what a lead is told ────────────────────────────────────────────────────

def test_a_lead_is_handed_the_rules_the_person_stated_as_their_own_material(db, monkeypatch):
    from src.apollo import knows
    asked = []

    def stated_rules(owner, limit=30, where=None):
        asked.append((owner, limit))
        return ["Never email a customer without showing me first.", "Prefer apt over snap.  ", ""]
    monkeypatch.setattr(knows, "stated_rules", stated_rules)
    parts = _parts(db, _goal(db))
    rules = [m for m in parts["context_messages"] if "wants work done" in m["content"]]
    assert len(rules) == 1 and asked == [(ADA, runs.RULES_MAX)]
    assert "- Never email a customer without showing me first.\n- Prefer apt over snap." in rules[0]["content"]
    assert rules[0]["metadata"]["tool_gate_untrusted"] is False


def test_rules_that_cant_be_read_never_stop_a_run(db, monkeypatch):
    from src.apollo import knows
    monkeypatch.setattr(knows, "stated_rules", lambda *a, **k: (_ for _ in ()).throw(OSError("no store")))
    parts = _parts(db, _goal(db))
    assert not [m for m in parts["context_messages"] if "wants work done" in m["content"]]


def test_the_plan_an_earlier_run_left_rides_along_as_outside_content(db):
    t = _goal(db)
    first = _parts(db, t)
    assert "The plan your earlier run" not in first["system_prompt"]
    assert "Before anything else, call `update_plan`" in first["system_prompt"]
    P.set_plan(db, t, "- [x] Find three venues\n- [ ] Hold the date")
    db.commit()
    again = _parts(db, t)
    assert "The plan your earlier run on this left is in your context" in again["system_prompt"]
    (left,) = [m for m in again["context_messages"] if "the plan your earlier run on this left" in m["content"]]
    assert "- [x] Find three venues\n- [ ] Hold the date" in left["content"]
    assert left["metadata"]["tool_gate_untrusted"] is True, "a model's own writing is not the person's"


def test_what_the_person_answered_survives_the_runs_start_and_is_theirs(db, monkeypatch):
    monkeypatch.setattr("src.agents.hires.task_ids_of", lambda d, hire_id: ["sched-1"])
    from core.database import AgentHire, ScheduledTask
    t = _goal(db)
    db.add(AgentHire(id=t.hire_id, owner=ADA, agent_id="ops", version="1", name="Ops"))
    db.add(ScheduledTask(id="sched-1", owner=ADA, name="Lead run", prompt="x", task_type="llm",
                         schedule="once"))
    T.set_state(t, "needs_you", question="Harbour Hall or The Mill?")
    db.commit()
    T.answer(db, ADA, t.id, "The Mill")
    run, why = runs.prepare(db, ADA, t)             # this wrote over the answer on the task
    assert run == "sched-1" and t.next_step == "Ops is on it."
    parts = _parts(db, t)["context_messages"]
    brief = parts[0]
    assert "I answered: The Mill" in brief["content"]
    assert brief["metadata"]["tool_gate_untrusted"] is False
    # The question is the lead's own writing (a page it read may have shaped
    # it), so it comes back as outside content, apart from the person's answer.
    assert "Harbour Hall or The Mill?" not in brief["content"]
    (asked,) = [m for m in parts if "the question your earlier run asked" in m["content"]]
    assert "Harbour Hall or The Mill?" in asked["content"]
    assert asked["metadata"]["tool_gate_untrusted"] is True
    # Being planned is being handed it: this run's report is the goal's.
    from src.apollo import progress as P
    assert not P.unheard(db, t)


def test_a_reviewer_is_handed_the_work_it_reviews(db):
    from core.database import ApolloTask
    goal = _goal(db)
    child = F.hand_off(db, ADA, goal, from_agent="ops", to_agent="writer", brief="Write the intro",
                       review_by="checker")
    F.landed(db, child, "Intro: Small teams ship faster.\nSecond line.", "Intro written.")
    db.commit()
    review = (db.query(ApolloTask).filter(ApolloTask.parent_id == child.id).one())
    assert "The work, as Writer reported it:" in review.brief
    assert "Intro: Small teams ship faster." in review.brief
    assert "Its brief:\nWrite the intro" in review.brief


def test_reports_a_stopped_run_was_handed_are_handed_to_the_next_one(db):
    from core.database import utcnow_naive
    from datetime import timedelta
    goal = _goal(db)
    child = F.hand_off(db, ADA, goal, from_agent="ops", to_agent="writer", brief="Find venues")
    F.landed(db, child, "Three venues found.", "Three venues found.")
    db.commit()
    started = utcnow_naive() - timedelta(seconds=5)
    assert len(F.reports_for(db, ADA, goal)) == 1
    F.mark_seen(db, ADA, goal)                       # the run that then stopped read them
    assert F.reports_for(db, ADA, goal) == []
    assert F.hand_back(db, ADA, goal, started) == 1
    assert [m["body"] for m in F.reports_for(db, ADA, goal)] == ["Three venues found."]
    assert F.hand_back(db, ADA, goal, None) == 0


def test_an_ask_names_its_asker_by_name(db, monkeypatch):
    from src.apollo import fleet_tool
    goal = _goal(db)
    monkeypatch.setattr(runs, "prepare", lambda d, owner, t, **k: (None, ""))
    fleet_tool._do(db, ADA, goal, "ops", {"action": "ask", "agent": "checker",
                                          "question": "Is Tuesday free?"})
    (asked,) = F.children(db, ADA, goal)
    assert asked.brief.startswith("Answer this one question for Ops, with what your answer rests on:")


def test_a_saved_agent_on_a_goal_owes_its_report_not_its_usual_delivery():
    src = (REPO / "src" / "agents" / "runtime.py").read_text(encoding="utf-8")
    assert 'delivers = ({"kind": "answer"},) if _apollo else manifest.delivers' in src


# ── which chat a line lands in ─────────────────────────────────────────────

def test_a_line_about_a_goal_in_a_space_lands_in_that_spaces_chat(db, apollo_db):
    home = S.create(db, ADA, "Home")
    db.commit()
    inside = _goal(db, "Fix the gutter", space_id=home.id)
    top = _goal(db, "Renew the domain")
    chats = _Chats()
    assert C.post_line(chats, ADA, "Done: Fix the gutter.", {"apollo_task_id": inside.id}) is True
    assert C.post_line(chats, ADA, "Done: Renew the domain.", {"apollo_task_id": top.id}) is True
    # The run-stopped line spells its key the older way; it is read too.
    assert C.post_line(chats, ADA, "Stopped.", {"apollo_task": inside.id, "kind": "run_failed"}) is True
    assert C.post_line(chats, ADA, "A check-in.", {"apollo": "checkin"}) is True
    db.expire_all()
    space_chat = S.get(db, ADA, home.id).session_id
    assert space_chat and space_chat != "s-apollo"
    assert [sid for sid, _line, _meta in chats.lines] == [space_chat, "s-apollo", space_chat, "s-apollo"]
    assert C.post_line(None, ADA, "x", {}) is False and C.post_line(chats, "", "x", {}) is False


def test_another_persons_task_id_never_picks_the_chat(db):
    bob = T.create(db, "bob", title="Bob's", pick=lambda o, x: None)
    db.commit()
    assert C._line_chat(db, ADA, {"apollo_task_id": bob.id}) == "s-apollo"


def test_starting_a_goal_from_the_form_says_on_it_in_the_chat_once(apollo_db, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.apollo_routes as apollo_routes
    import src.apollo.tool as tool
    manager = signed_in(monkeypatch, tmp_path / "auth")
    d = apollo_db()
    _apollo_chat(d, owner=ADMIN)
    d.close()
    monkeypatch.setattr(runs, "prepare", lambda db, owner, t, **k: ("sched-1", ""))
    started = []

    async def start_run(run):
        started.append(run)
        return True
    monkeypatch.setattr(tool, "start_run", start_run)
    import src.apollo.lead as lead
    monkeypatch.setattr(lead, "pick_lead", lambda owner, text: {"id": "ops"})
    import src.agents.catalogue as catalogue
    monkeypatch.setattr(catalogue, "get_agent", lambda owner, agent_id: LEAD)
    app = as_person(FastAPI(), ADMIN, auth_manager=manager)
    app.state.session_manager = chats = _Chats()
    app.include_router(apollo_routes.setup_apollo_routes())
    client = TestClient(app)

    out = client.post("/api/apollo/tasks", json={"title": "Renew the domain", "start": True}).json()
    assert started == ["sched-1"]
    assert chats.lines == [("s-apollo",
                            "On it: “Renew the domain”. Ops is leading; I'll say when it's done or needs you.",
                            {"source": "apollo", "apollo_task_id": out["id"], "kind": "on_it",
                             "state": "working"})]
    # Made but not started, or a sub-task: nothing is said.
    client.post("/api/apollo/tasks", json={"title": "Later", "start": False})
    client.post("/api/apollo/tasks", json={"title": "A part", "parent_id": out["id"], "start": True})
    assert len(chats.lines) == 1
    assert C.on_it_line("Fix it", "Ops lead").startswith("On it: “Fix it”. Ops lead is leading")


def test_the_pane_is_told_the_name_the_person_gave_their_apollo(apollo_db, tmp_path, monkeypatch):
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    import routes.apollo_routes as apollo_routes
    manager = signed_in(monkeypatch, tmp_path / "auth")
    app = as_person(FastAPI(), ADMIN, auth_manager=manager)
    app.include_router(apollo_routes.setup_apollo_routes())
    client = TestClient(app)
    assert client.get("/api/apollo/state").json()["name"] == "Apollo"      # none chosen yet
    d = apollo_db()
    _apollo_chat(d, owner=ADMIN, name="Jarvis")
    d.close()
    assert client.get("/api/apollo/state").json()["name"] == "Jarvis"


# ── quiet between goals ────────────────────────────────────────────────────

def _tick(sched, task_id, SessionLocal):
    """One tick of a scheduled task as the scheduler runs it: the run, then
    its result delivered where the task says."""
    from core.database import ScheduledTask
    d = SessionLocal()
    try:
        task = d.query(ScheduledTask).filter(ScheduledTask.id == task_id).first()

        async def go():
            result = await sched._execute_llm_task(task, d, run_id="r1")
            await sched._deliver_task_result(task, result, d)
            return result
        return asyncio.run(go())
    finally:
        d.close()


def test_a_check_in_with_nothing_to_say_puts_nothing_in_the_chat(db, apollo_db):
    from core.database import ScheduledTask
    from src.task_scheduler import TaskScheduler
    R.save(db, ADA, checkin_hours=1)
    task_id = R.row(db, ADA).checkin_task_id
    db.commit()
    assert db.query(ScheduledTask).filter(ScheduledTask.id == task_id).one().output_target == "none"
    chats = _Chats()
    sched = TaskScheduler(chats)
    assert _tick(sched, task_id, apollo_db).startswith("Nothing changed")
    assert chats.lines == [], "a quiet check-in wrote into Apollo's chat"
    t = _goal(db, "Renew the domain")
    T.set_state(t, "needs_you", question="Two years or five?")
    db.commit()
    assert _tick(sched, task_id, apollo_db) == "Spoke: 1 new."
    assert [line for _sid, line, _meta in chats.lines] == [
        "“Renew the domain” needs you: Two years or five?"], "news is said once, and only the news"


def test_a_check_in_made_before_this_is_set_right_the_first_time_it_runs(db, apollo_db):
    from core.database import ScheduledTask
    from src.task_scheduler import TaskScheduler
    R.save(db, ADA, checkin_hours=2)
    task_id = R.row(db, ADA).checkin_task_id
    db.query(ScheduledTask).filter(ScheduledTask.id == task_id).one().output_target = "session"
    db.commit()
    chats = _Chats()
    _tick(TaskScheduler(chats), task_id, apollo_db)
    assert chats.lines == []
    db.expire_all()
    assert db.query(ScheduledTask).filter(ScheduledTask.id == task_id).one().output_target == "none"
    # Changing how often it looks keeps it quiet.
    R.save(db, ADA, checkin_hours=6)
    assert db.query(ScheduledTask).filter(ScheduledTask.id == task_id).one().output_target == "none"


# ── a goal worded like a web lookup, in Apollo's own chat ──────────────────

def test_apollos_chat_keeps_the_apollo_tool_on_a_web_worded_turn_and_nothing_else_does():
    src = (REPO / "routes" / "chat_routes.py").read_text(encoding="utf-8")
    web = src[src.index("if _explicit_web_intent:"):src.index("if _search_enabled:")]
    assert '"apollo",             # Apollo\'s tasks and notebook are personal' in web
    keep = web[web.index("# Apollo. In the person's own Apollo chat"):]
    assert "apollo_session_for(_wdb, ctx.user, session) is not None" in keep
    assert '_withholds.allow("apollo")' in keep and '"fleet"' not in keep
    guard = keep[keep.index("if not incognito"):keep.index("def _apollo_chat_off_the_loop")]
    for held in ("not incognito", "not summoned_agent", "ctx.user", "not _delegated_credential"):
        assert held in guard, held
